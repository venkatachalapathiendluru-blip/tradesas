"""
Phase 2A — deterministic self-correction evidence (TradeEpisode) tests.

Covers ``cai.episode`` and its CAI integration:
  * episode identity, deterministic/stable episode ids, chronological timeline
  * expected vs actual comparison (MATCH / DIVERGENCE / UNKNOWN)
  * the FIRST observable divergence is the earliest one, and a later
    divergence never replaces it
  * decision quality: BAD_DECISION requires two authoritative layers to agree;
    weaker evidence yields POSSIBLE_* or UNKNOWN, never a stronger claim
  * IV / structure / orderflow as OBSERVED evidence with POSSIBLE contributors
  * news + trap linkage is timestamp-window only, never causal
  * paper (synthetic) and live executions qualify identically
  * privacy: no user identity, broker ids, tokens or source PKs
  * MarketStateContext is the documented one-query state-injection seam and is
    semantically identical to HistoricalMarketState.get_latest_before
  * synthetic market state is never used as an observed fact
  * CAI integration: episode findings stay ACTION=RESEARCH with no executable
    parameter change, through the existing audit lifecycle

No broker, AI provider, or network is contacted.  The authoritative classifier
(mbie.trade_memory.outcomes.classify_trade_outcome) stays the single source of
execution outcome; UNKNOWN stays UNKNOWN.

NOTE: ``HistoricalMarketState.get_latest_before`` is strictly ``<`` the target
timestamp, so execution timestamps are always placed AFTER their spot-state
timestamps to keep classification genuine.
"""
import datetime
import json

import pytest
import pytz
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.test.utils import override_settings

pytestmark = [pytest.mark.django_db]

IST = pytz.timezone("Asia/Kolkata")
D = datetime.date(2026, 9, 10)

ENTRY_ST = (9, 20)     # entry spot state
EXEC_TS = (9, 25)      # execution timestamp
CLOSE_ST = (14, 25)    # close spot state
CLOSE_TS = (14, 30)    # close timestamp


def _ist_spec(d, spec):
    return IST.localize(datetime.datetime(d.year, d.month, d.day, *spec))


def _make_user(name="trader1"):
    from django.contrib.auth.models import User

    return User.objects.create_user(name, password="x")


def _cell(value, synthetic=False, freshness=None):
    return {
        "value": value,
        "source": "test",
        "observed_at": None,
        "freshness": freshness or ("SYNTHETIC" if synthetic else "FRESH"),
        "is_synthetic": synthetic,
        "detail": "",
    }


def _make_state(index, ts, spot, synthetic=False, iv=None, pcr=None, master=None,
                structure=None, cvd=None):
    from mbie.models import HistoricalMarketState

    state = {
        "identity": {"index": index, "timestamp": ts.isoformat(), "trading_date": str(D)},
        "price": {"ltp": _cell(spot, synthetic=synthetic)},
    }
    if iv is not None:
        state["options"] = {"atm_iv": _cell(iv, synthetic=synthetic), "pcr": _cell(pcr or 1.0)}
    elif pcr is not None:
        state["options"] = {"pcr": _cell(pcr)}
    if master is not None:
        state["signal_context"] = {"master_direction": _cell(master)}
    if structure is not None:
        state["market_structure"] = {"structure_type": _cell(structure)}
    if cvd is not None:
        state["orderflow"] = {"cvd_net": _cell(cvd)}
    return HistoricalMarketState.objects.create(index=index, timestamp=ts, state_json=state)


def _seed_spots(entry_spot=24000.0, close_spot=24150.0, **kw):
    _make_state("NIFTY", _ist_spec(D, ENTRY_ST), entry_spot, **kw)
    _make_state("NIFTY", _ist_spec(D, CLOSE_ST), close_spot, **kw)


def _make_signal(direction="CE", outcome="LOSS", entry_lo=100.0, entry_hi=120.0,
                 stop_loss=80.0, target1=150.0, at=(9, 15)):
    from accounts.models import TradeSignal

    sig = TradeSignal.objects.create(
        index="NIFTY", direction=direction, confidence="MEDIUM", confidence_score=60,
        spot=24000.0, atm=24000, strike=24000,
        entry_lo=entry_lo, entry_hi=entry_hi, target1=target1, target2=200.0,
        stop_loss=stop_loss, strategy_source="TREND", outcome=outcome,
        trap_type="", failure_reason="", pnl_pct=-9.0, signal_type="MAIN", vix=14.0, pcr=0.9,
    )
    # stop_loss via update(): a pre-cap historical row keeps its authored stop
    # (TradeSignal.save caps new intraday stops at 12% — stop_cap.py)
    TradeSignal.objects.filter(pk=sig.pk).update(generated_at=_ist_spec(D, at), stop_loss=stop_loss)
    return TradeSignal.objects.get(pk=sig.pk)


def _make_execution(user, *, symbol="P1", closed_at=None, **over):
    from mbie.trade_memory.services import create_trade_memory_from_execution

    ts_exec = over.pop("timestamp_executed", _ist_spec(D, EXEC_TS))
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
        "sl_price_requested": 80.0,
        "target1_price_requested": 150.0,
        "timestamp_requested": ts_exec,
        "timestamp_executed": ts_exec,
        "order_type": "LIMIT",
        "product_type": "MIS",
        "validity": "DAY",
        "exchange": "NFO",
        "exchange_timestamp": ts_exec,
        "timestamp_closed": closed_at or _ist_spec(D, CLOSE_TS),
        "entry_cost": 6500.0,
        "net_pnl": 1000.0,
        "gross_pnl": 1000.0,
        "exit_price_actual": 115.0,
        "exit_fill_verified": True,
        "exit_reason": "TARGET",
        "data_source": "UPSTOX",
        "is_synthetic": False,
        "data_quality": "FRESH",
        "provenance": "test_phase2a",
        "source_system": "autotrade",
        "source_trade_pk": 1,
    }
    data.update(over)
    mem, created = create_trade_memory_from_execution(data, user)
    assert created
    return mem


def _news(at, title="RBI policy commentary", sentiment="NEGATIVE", impact=0.8):
    from marketdata.models import MarketNews

    return MarketNews.objects.create(
        title=title, content="", source="test", published_dt=_ist_spec(D, at),
        sentiment=sentiment, impact_score=impact, sectors=["IT"],
    )


def _trap(at, trap_type="BUYER_TRAP"):
    from traps.models import TrapSignal

    row = TrapSignal.objects.create(
        index="NIFTY", trap_type=trap_type, action="WAIT", confidence=70,
        status="ACTIVE", spot=24000.0, strike=24000, expiry="",
    )
    traps = __import__("django.apps", fromlist=["apps"]).apps.get_model("traps", "TrapSignal")
    traps.objects.filter(pk=row.pk).update(created_at=_ist_spec(D, at))
    return row


def _episodes():
    from cai.episode import build_episode_bundle

    return build_episode_bundle(D, "NIFTY")


def _only_episode():
    bundle = _episodes()
    assert bundle["counts"]["total"] == 1, bundle["counts"]
    return bundle["episodes"][0]


# ── episode identity, determinism, timeline ────────────────────────────────

def test_episode_identity_and_chronological_timeline():
    user = _make_user()
    sig = _make_signal(direction="CE", outcome="WIN_T1")
    _seed_spots(24000.0, 24150.0)
    _make_execution(user, signal_id=str(sig.pk), net_pnl=1500.0)

    ep = _only_episode()
    assert ep["episode_id"].startswith("EP-")
    ident = ep["identity"]
    assert ident["tm_id"].startswith(("TM-", "SRC-"))
    assert ident["index"] == "NIFTY"
    assert ident["trade_direction"] == "CE"
    assert ident["signal_linkage"] == "LINKED"
    assert ident["signal_id"] == sig.pk
    assert ident["t_signal"] == "09:15"
    assert ident["t_executed"] == "09:25"
    assert ident["t_closed"] == "14:30"

    stages = [e["stage"] for e in ep["timeline"]]
    assert stages[0] == "SIGNAL"
    assert "ENTRY" in stages and "EXIT" in stages
    assert "STATE_AT_ENTRY" in stages
    times = [e["at"] for e in ep["timeline"]]
    assert times == sorted(times), ep["timeline"]


def test_episode_is_deterministic_across_repeated_builds():
    user = _make_user()
    sig = _make_signal()
    _seed_spots(24000.0, 23850.0)
    _make_execution(user, symbol="DET1", signal_id=str(sig.pk), net_pnl=-800.0)

    a = json.dumps(_episodes(), sort_keys=True, default=str)
    b = json.dumps(_episodes(), sort_keys=True, default=str)
    assert a == b


def test_episode_ids_are_stable_per_execution():
    user = _make_user()
    _seed_spots(24000.0, 24150.0)
    _make_execution(user, symbol="STB1")
    first = _only_episode()["episode_id"]
    assert _only_episode()["episode_id"] == first


# ── expectation capture (never invented) ────────────────────────────────────

def test_linked_episode_captures_signal_expectation():
    user = _make_user()
    sig = _make_signal(direction="CE", outcome="WIN_T1", entry_lo=100.0, entry_hi=120.0,
                       stop_loss=80.0, target1=150.0)
    _seed_spots(24000.0, 24150.0)
    _make_execution(user, symbol="EXP1", signal_id=str(sig.pk))

    exp = _only_episode()["expectation"]
    assert exp["expected_underlying_direction"] == "UP"
    assert exp["expected_trade_direction"] == "CE"
    assert exp["expected_entry_band"] == "100.0-120.0"
    assert exp["expected_sl"] == 80.0
    assert exp["expected_target1"] == 150.0
    assert exp["expected_vix"] == 14.0
    assert exp["expected_pcr"] == 0.9
    assert exp["signal_family"] == "MAIN"
    assert exp["signal_outcome"] == "WIN_T1"


def test_unlinked_episode_never_invents_expectation():
    user = _make_user()
    _seed_spots(24000.0, 24150.0)
    _make_execution(user, symbol="UNL1", signal_id="NotAValidRef")

    ep = _only_episode()
    assert ep["identity"]["signal_linkage"] == "UNLINKED"
    assert ep["identity"]["signal_id"] is None
    exp = ep["expectation"]
    assert exp["expected_underlying_direction"] == "UNKNOWN"
    assert exp["expected_trade_direction"] == "UNKNOWN"
    assert exp["expected_entry_band"] == "UNKNOWN"
    assert exp["expected_sl"] is None
    assert exp["expected_vix"] is None
    assert any("unrecorded" in u for u in ep["unknowns"])


def test_missing_market_state_keeps_actual_unknown():
    user = _make_user()
    _make_execution(user, symbol="NOSTATE", net_pnl=-100.0)   # no state rows at all

    ep = _only_episode()
    assert ep["actual"]["actual_underlying_direction"] == "UNKNOWN"
    assert ep["actual"]["underlying_move_pct"] is None
    assert ep["market_state"]["at_entry"]["available"] is False
    assert ep["episode_complete"] is False


def test_synthetic_state_never_used_as_observed_fact():
    user = _make_user()
    _seed_spots(24000.0, 24150.0, synthetic=True)
    _make_execution(user, symbol="SYN1", net_pnl=-100.0)

    ep = _only_episode()
    assert ep["actual"]["actual_underlying_direction"] == "UNKNOWN"
    assert ep["market_state"]["at_entry"]["ltp"] is None
    assert ep["market_state"]["at_entry"]["ltp_synthetic"] is True
    assert any("Genuine market state missing" in u for u in ep["unknowns"])


# ── expected vs actual ──────────────────────────────────────────────────────

def test_expected_vs_actual_all_match_for_clean_execution():
    user = _make_user()
    sig = _make_signal(direction="CE", outcome="WIN_T1")
    _seed_spots(24000.0, 24150.0)
    _make_execution(user, symbol="CLN1", signal_id=str(sig.pk), net_pnl=1500.0,
                    exit_price_actual=115.0, exit_reason="TARGET")

    from cai.episode import compare_expected_actual

    rows = compare_expected_actual(_only_episode())
    assert {r["dimension"] for r in rows} == {
        "trade_direction", "underlying_direction", "option_premium_response",
        "entry_price_band", "sl_discipline", "exit_alignment",
    }
    assert all(r["result"] == "MATCH" for r in rows), rows


def test_expected_vs_actual_reports_each_divergence():
    user = _make_user()
    sig = _make_signal(direction="CE", outcome="LOSS", entry_lo=100.0, entry_hi=120.0)
    _seed_spots(24000.0, 24150.0)      # underlying UP
    # filled far above the published band AND premium decayed → two divergences
    _make_execution(user, symbol="DIV1", signal_id=str(sig.pk), net_pnl=-400.0,
                    entry_price_actual=160.0, exit_price_actual=150.0,
                    sl_price_requested=90.0, exit_reason="EOD")

    rows = {r["dimension"]: r for r in _only_episode()["expected_vs_actual"]}
    assert rows["entry_price_band"]["result"] == "DIVERGENCE"
    assert rows["entry_price_band"]["actual"] == 160.0
    assert rows["option_premium_response"]["result"] == "DIVERGENCE"
    assert rows["sl_discipline"]["result"] == "DIVERGENCE"
    assert rows["exit_alignment"]["result"] == "DIVERGENCE"
    assert rows["underlying_direction"]["result"] == "MATCH"
    assert rows["trade_direction"]["result"] == "MATCH"


def test_exit_alignment_flags_off_bracket_exit_as_deviation_not_cause():
    user = _make_user()
    _seed_spots(24000.0, 24150.0)
    _make_execution(user, symbol="OFFB", exit_reason="TIMESTOP")

    rows = {r["dimension"]: r for r in _only_episode()["expected_vs_actual"]}
    row = rows["exit_alignment"]
    assert row["actual"] == "TIMESTOP"
    assert row["result"] == "DIVERGENCE"
    assert "not a cause" in row["note"]


# ── first divergence: earliest, never replaced by a later one ───────────────

def test_first_divergence_is_the_earliest_not_the_latest():
    user = _make_user()
    # signal layer silent (EXPIRED) so the earliest observable divergence is the
    # 09:25 entry fill, NOT the 14:30 close.
    sig = _make_signal(direction="CE", outcome="EXPIRED", entry_lo=100.0, entry_hi=120.0)
    _seed_spots(24000.0, 23850.0)       # underlying DOWN (late divergence at close)
    # entry fills outside the band at 09:25 (early divergence) + premium decays
    _make_execution(user, symbol="FDR1", signal_id=str(sig.pk), net_pnl=-800.0,
                    entry_price_actual=160.0, exit_price_actual=120.0)

    ep = _only_episode()
    first = ep["first_divergence"]
    assert first["category"] == "ENTRY_TIMING"       # 09:25, not the 14:30 close
    assert first["at"] == "09:25"
    # the later divergences are still reported, just not as "first"
    later = {c["category"] for c in ep["divergence_candidates"]}
    assert "UNDERLYING_DIRECTION" in later
    assert "OPTION_PREMIUM_RESPONSE" in later
    assert first["alternatives_considered"] == len(ep["divergence_candidates"]) - 1


def test_later_divergence_never_replaces_the_first_one():
    user = _make_user()
    sig = _make_signal(direction="CE", outcome="LOSS")
    _seed_spots(24000.0, 23850.0)
    _make_execution(user, symbol="FDR2", signal_id=str(sig.pk), net_pnl=-800.0,
                    timestamp_sl_triggered=_ist_spec(D, (14, 29)))

    ep = _only_episode()
    cats = [(c["at"], c["category"]) for c in ep["divergence_candidates"]]
    assert cats == sorted(cats), cats                      # chronological
    assert ep["first_divergence"]["category"] == cats[0][1]


def test_first_divergence_unknown_when_nothing_diverged():
    user = _make_user()
    _seed_spots(24000.0, 24150.0)
    _make_execution(user, symbol="NOD1", exit_reason="TARGET", net_pnl=1500.0)

    ep = _only_episode()
    # only the unlinked-expectation divergences exist; a fully clean, linked,
    # gap-free episode must report UNKNOWN rather than inventing one.
    assert ep["first_divergence"]["category"] in ("UNKNOWN", "SIGNAL_DIRECTION")
    if ep["first_divergence"]["category"] == "UNKNOWN":
        assert ep["first_divergence"]["causal_status"] == "unknown"


def test_signal_direction_divergence_is_anchored_at_the_signal():
    user = _make_user()
    sig = _make_signal(direction="CE", outcome="LOSS")
    _seed_spots(24000.0, 24150.0)      # underlying UP, premium UP → clean execution
    _make_execution(user, symbol="SD1", signal_id=str(sig.pk), net_pnl=1500.0)

    first = _only_episode()["first_divergence"]
    assert first["category"] == "SIGNAL_DIRECTION"
    assert first["at"] == "09:15"
    assert first["causal_status"] == "observed"


def test_underlying_divergence_anchored_at_first_state_that_went_wrong():
    user = _make_user()
    _seed_spots(24000.0, 23900.0)                 # entry 24000 → close 23900 (DOWN)
    _make_state("NIFTY", _ist_spec(D, (10, 0)), 24010.0)   # still fine for a CE
    _make_state("NIFTY", _ist_spec(D, (10, 30)), 23900.0)  # FIRST wrong side
    _make_execution(user, symbol="UW1", net_pnl=-800.0, exit_price_actual=90.0)

    ep = _only_episode()
    assert ep["actual"]["actual_underlying_direction"] == "DOWN"
    first = ep["first_divergence"]
    assert first["category"] == "UNDERLYING_DIRECTION"
    assert first["at"] == "10:30"
    assert "First observed at the timestamp above" in first["evidence"][0]


def test_divergence_tie_is_broken_deterministically():
    """Same instant → fixed category order, never dict/set ordering."""
    user = _make_user()
    _seed_spots(24000.0, 23850.0)      # direction wrong AND premium decayed
    _make_execution(user, symbol="TIE1", net_pnl=-800.0, exit_price_actual=90.0)

    ep = _only_episode()
    cats = [c["category"] for c in ep["divergence_candidates"]]
    assert cats.count("UNDERLYING_DIRECTION") == 1
    assert cats.count("OPTION_PREMIUM_RESPONSE") == 1
    # both are anchored at close; UNDERLYING_DIRECTION outranks the premium
    # symptom in the fixed tie-break order
    assert cats.index("UNDERLYING_DIRECTION") < cats.index("OPTION_PREMIUM_RESPONSE")
    assert ep["first_divergence"]["category"] == "UNDERLYING_DIRECTION"


# ── decision quality: bad decision vs bad luck ──────────────────────────────

def test_bad_decision_requires_both_authoritative_layers_to_agree():
    user = _make_user()
    sig = _make_signal(direction="CE", outcome="LOSS")
    _seed_spots(24000.0, 23850.0)      # execution layer: direction wrong
    _make_execution(user, symbol="BD1", signal_id=str(sig.pk), net_pnl=-800.0,
                    exit_price_actual=90.0)

    ep = _only_episode()
    assert ep["actual"]["outcome"] == "LOSS"
    assert ep["decision_quality"] == "BAD_DECISION"
    assert any("Both authoritative layers" in b for b in ep["decision_quality_basis"])


def test_possible_bad_decision_when_only_execution_layer_agrees():
    user = _make_user()
    sig = _make_signal(direction="CE", outcome="EXPIRED")    # signal layer silent
    _seed_spots(24000.0, 23850.0)
    _make_execution(user, symbol="PBD1", signal_id=str(sig.pk), net_pnl=-800.0,
                    exit_price_actual=90.0)

    ep = _only_episode()
    assert ep["decision_quality"] == "POSSIBLE_BAD_DECISION"
    assert not any("Both authoritative layers" in b for b in ep["decision_quality_basis"])


def test_possible_bad_luck_when_direction_came_true_but_money_was_lost():
    user = _make_user()
    sig = _make_signal(direction="CE", outcome="EXPIRED")
    _seed_spots(24000.0, 24150.0)      # underlying UP
    _make_execution(user, symbol="PBL1", signal_id=str(sig.pk), net_pnl=-300.0,
                    exit_price_actual=97.0)

    ep = _only_episode()
    assert ep["actual"]["outcome"] == "DIRECTION_WIN_LOSS"
    assert ep["decision_quality"] == "POSSIBLE_BAD_LUCK"
    types = {c["type"] for c in ep["root_cause_candidates"]}
    assert "OPTION_MECHANICS" in types


def test_decision_quality_unknown_for_unknown_outcome():
    user = _make_user()
    _seed_spots(24000.0, 24150.0)
    _make_execution(user, symbol="DQU", net_pnl=None)

    ep = _only_episode()
    assert ep["actual"]["outcome"] == "UNKNOWN"
    assert ep["decision_quality"] == "UNKNOWN"


def test_degraded_record_makes_no_decision_quality_claim():
    user = _make_user()
    _seed_spots(24000.0, 24150.0)
    _make_execution(user, symbol="STALE1", data_quality="STALE", net_pnl=None)

    ep = _only_episode()
    assert ep["decision_quality"] == "UNKNOWN"
    assert any("degraded" in b for b in ep["decision_quality_basis"])


# ── paper vs live qualify identically ───────────────────────────────────────

def test_paper_and_live_qualify_identically():
    user = _make_user()
    sig = _make_signal(direction="CE", outcome="LOSS")
    _seed_spots(24000.0, 23850.0)
    _make_execution(user, symbol="LIVE1", signal_id=str(sig.pk), net_pnl=-800.0,
                    exit_price_actual=90.0)
    live = _only_episode()

    # identical facts, marked synthetic (paper)
    TradeMemory = __import__(
        "mbie.trade_memory.models", fromlist=["TradeMemory"]
    ).TradeMemory
    mem = TradeMemory.objects.get(trade_id=live["identity"]["tm_id"])
    TradeMemory.objects.filter(pk=mem.pk).update(is_synthetic=True, data_quality="SYNTHETIC")
    paper = _only_episode()

    assert paper["identity"]["is_paper"] is True
    assert live["identity"]["is_paper"] is False
    assert paper["first_divergence"] == live["first_divergence"]
    assert paper["decision_quality"] == live["decision_quality"]
    assert paper["actual"]["outcome"] == live["actual"]["outcome"]


# ── IV, structure and orderflow: observed fact, possible contributor ────────

def test_iv_contraction_is_observed_with_a_possible_contributor():
    user = _make_user()
    _make_state("NIFTY", _ist_spec(D, ENTRY_ST), 24000.0, iv=22.0, pcr=1.1, cvd=120,
                structure="TREND_UP", master="BULLISH")
    _make_state("NIFTY", _ist_spec(D, CLOSE_ST), 24010.0, iv=15.0, pcr=0.6, cvd=-300,
                structure="RANGE", master="NEUTRAL")
    _make_execution(user, symbol="IV1", net_pnl=-300.0, exit_price_actual=95.0)

    ep = _only_episode()
    iv_c = [c for c in ep["divergence_candidates"] if c["category"] == "IV"]
    assert len(iv_c) == 1
    # compact candidate shape (full detail lives on first_divergence)
    assert set(iv_c[0]) == {
        "category", "at", "stage", "causal_status", "linkage_only", "confidence", "note",
    }
    assert iv_c[0]["causal_status"] == "observed"
    assert iv_c[0]["linkage_only"] is False
    # IV contraction is anchored at close and outranks the premium symptom
    assert ep["first_divergence"]["category"] == "IV"
    assert "22.0" in ep["first_divergence"]["expected"]
    assert "15.0" in ep["first_divergence"]["actual"]

    causes = {c["type"]: c for c in ep["root_cause_candidates"]}
    assert causes["IMPLIED_VOLATILITY"]["causal_status"] == "possible"
    assert causes["IMPLIED_VOLATILITY"]["confidence"] == "MEDIUM"
    assert "MARKET_STRUCTURE" in causes
    assert "ORDER_FLOW" in causes
    assert "OPTION_ACTIVITY" in causes
    for c in ep["root_cause_candidates"]:
        assert c["confidence"] in ("LOW", "MEDIUM", "HIGH", "UNKNOWN")
        assert c["causal_status"] in ("observed", "possible", "unknown")


# ── news / trap linkage is not causality ────────────────────────────────────

def test_news_inside_window_is_linked_without_causal_claim():
    user = _make_user()
    _news((10, 0), title="RBI holds rates", sentiment="NEGATIVE", impact=0.9)
    _seed_spots(24000.0, 23850.0)
    _make_execution(user, symbol="NW1", net_pnl=-800.0, exit_price_actual=90.0)

    ep = _only_episode()
    assert ep["news_trap"]["causality"] == "not_established"
    assert ep["news_trap"]["linkage_rule"].startswith("timestamp window")
    assert len(ep["news_trap"]["news"]) == 1
    assert "10:00" in ep["news_trap"]["news"][0]["at"]

    news_c = [c for c in ep["divergence_candidates"] if c["category"] == "NEWS"]
    assert len(news_c) == 1
    assert news_c[0]["causal_status"] == "possible"
    assert news_c[0]["linkage_only"] is True
    assert "causality not established" in news_c[0]["note"]


def test_news_outside_the_episode_window_is_not_linked():
    user = _make_user()
    _news((9, 0))                      # before signal/entry request → out of window
    _seed_spots(24000.0, 23850.0)
    _make_execution(user, symbol="NW2", net_pnl=-800.0, exit_price_actual=90.0)

    ep = _only_episode()
    assert ep["news_trap"]["news"] == []
    assert not [c for c in ep["divergence_candidates"] if c["category"] == "NEWS"]


def test_trap_inside_window_is_linked_without_causal_claim():
    user = _make_user()
    _trap((10, 30), trap_type="BUYER_TRAP")
    _seed_spots(24000.0, 23850.0)
    _make_execution(user, symbol="TR1", net_pnl=-800.0, exit_price_actual=90.0)

    ep = _only_episode()
    assert ep["news_trap"]["traps"][0]["trap_type"] == "BUYER_TRAP"
    trap_c = [c for c in ep["divergence_candidates"] if c["category"] == "TRAP"]
    assert len(trap_c) == 1
    assert trap_c[0]["causal_status"] == "possible"
    assert trap_c[0]["linkage_only"] is True


# ── recurrence dimensions ───────────────────────────────────────────────────

def test_recurrence_dimensions_and_session_rollup():
    user = _make_user()
    sig = _make_signal(direction="CE", outcome="LOSS")
    _seed_spots(24000.0, 23850.0)
    _make_execution(user, symbol="RC1", signal_id=str(sig.pk), net_pnl=-800.0,
                    exit_price_actual=90.0)
    _make_execution(user, symbol="RC2", signal_id="NotAValidRef", net_pnl=-800.0,
                    exit_price_actual=90.0, closed_at=_ist_spec(D, (14, 31)))

    bundle = _episodes()
    assert bundle["counts"]["total"] == 2
    assert bundle["counts"]["linked"] == 1
    assert bundle["counts"]["unlinked"] == 1

    for ep in bundle["episodes"]:
        dims = ep["recurrence_dimensions"]
        assert set(dims) == {
            "index", "trade_direction", "outcome", "first_divergence",
            "trap_type", "exit_reason", "signal_family",
        }
        assert dims["index"] == "NIFTY"

    rec = bundle["recurrence"]
    assert sum(rec["by_first_divergence"].values()) == 2
    assert "BAD_DECISION" in rec["by_decision_quality"]
    assert sum(rec["by_exit_reason"].values()) == 2


# ── privacy ─────────────────────────────────────────────────────────────────

def test_episode_evidence_contains_no_identifiers():
    user = _make_user("alice_secret")
    sig = _make_signal(direction="CE", outcome="LOSS")
    _seed_spots(24000.0, 23850.0)
    _make_execution(user, symbol="PRV1", signal_id=str(sig.pk), net_pnl=-800.0,
                    exit_price_actual=90.0, instrument_token="46341_X1",
                    broker_order_id="ORD-ALICE", broker_execution_id="EX-ALICE",
                    api_key="k_alice", api_secret="s_bob", account="acc123")

    blob = json.dumps(_episodes(), default=str)
    for forbidden in ("alice_secret", "ORD-ALICE", "EX-ALICE", "46341_X1", "k_alice",
                      "s_bob", "acc123", "test_phase2a_provenance_leak"):
        assert forbidden not in blob, forbidden

    # key-level tripwire across the serialized bundle
    forbidden_keys = (
        "user", "user_id", "username", "password", "broker_order_id",
        "broker_execution_id", "instrument_token", "access_token", "refresh_token",
        "api_key", "api_secret", "token", "account", "credential", "auth",
        "source_trade_pk", "order_id", "symbol",
    )

    def _walk(node):
        if isinstance(node, dict):
            for k, v in node.items():
                assert k not in forbidden_keys, f"leaked key {k!r}"
                _walk(v)
        elif isinstance(node, list):
            for v in node:
                _walk(v)

    _walk(json.loads(blob))


# ── state-injection seam + query behaviour ──────────────────────────────────

def test_market_state_context_matches_get_latest_before_exactly():
    from mbie.models import HistoricalMarketState
    from cai.episode import MarketStateContext

    grid = [(9, 0), (9, 20), (10, 0), (11, 30), (14, 25)]
    for h, m in grid:
        _make_state("NIFTY", _ist_spec(D, (h, m)), 24000.0 + h)
    ctx = MarketStateContext.load("NIFTY", _ist_spec(D, (8, 0)), _ist_spec(D, (15, 0)))

    targets = [
        (8, 30), (9, 0), (9, 0, 1), (9, 20), (10, 30), (14, 25), (14, 26), (23, 59),
    ]
    for h, *rest in targets:
        m = rest[0] if rest else 0
        target = _ist_spec(D, (h, m))
        expected = HistoricalMarketState.get_latest_before("NIFTY", target)
        actual = ctx.latest_before(target)
        assert (expected is None) == (actual is None), (h, m)
        if expected is not None:
            assert expected.pk == actual.pk, (h, m)
    assert len(ctx) == len(grid)


def test_episode_state_lookups_cost_one_query_regardless_of_trade_count():
    """The documented Phase-2 optimisation: constant state reads per session.

    The session state window is ONE query plus ONE boundary query — the newest
    state strictly before the window, which is what makes ``latest_before``
    equivalent to the canonical unbounded lookup for a target earlier than the
    first in-window row.  Both are per-session constants, so the count must not
    grow with the number of executions.
    """
    from cai.episode import MarketStateContext
    from cai.evidence import load_session_trade_memories

    user = _make_user()
    _seed_spots(24000.0, 23850.0)
    _make_execution(user, symbol="Q1")
    rows = load_session_trade_memories(D, "NIFTY")
    assert len(rows) == 1

    with CaptureQueriesContext(connection) as qc:
        ctx = MarketStateContext.load("NIFTY", *_window(rows))
    one_state_query = len(qc.captured_queries)
    assert one_state_query == 2, "1 window query + 1 pre-window boundary query"

    for i in range(4):
        _make_execution(user, symbol=f"QX{i}", closed_at=_ist_spec(D, (14, 31 + i)))
    rows = load_session_trade_memories(D, "NIFTY")
    assert len(rows) == 5
    with CaptureQueriesContext(connection) as qc:
        MarketStateContext.load("NIFTY", *_window(rows))
    assert len(qc.captured_queries) == one_state_query


def _window(rows):
    from cai.episode import _session_state_window

    return _session_state_window(rows)


def test_episode_bundle_queries_are_constant_in_trade_count():
    from cai.episode import build_episode_bundle
    from cai.evidence import classify_execution, load_session_trade_memories

    user = _make_user()
    _seed_spots(24000.0, 23850.0)
    _make_execution(user, symbol="Z1")
    rows = load_session_trade_memories(D, "NIFTY")
    classes = {tm.trade_id: classify_execution(tm) for tm in rows}

    with CaptureQueriesContext(connection) as qc:
        one = build_episode_bundle(D, "NIFTY", trade_memories=rows, classifications=classes)
    one_queries = len(qc.captured_queries)

    for i in range(4):
        _make_execution(user, symbol=f"ZY{i}", closed_at=_ist_spec(D, (14, 31 + i)))
    rows = load_session_trade_memories(D, "NIFTY")
    classes = {tm.trade_id: classify_execution(tm) for tm in rows}
    assert len(rows) == 5

    with CaptureQueriesContext(connection) as qc:
        five = build_episode_bundle(D, "NIFTY", trade_memories=rows, classifications=classes)
    assert len(qc.captured_queries) == one_queries, "query count must not grow with N"
    assert one["counts"]["total"] == 1 and five["counts"]["total"] == 5


def test_injected_ledger_read_is_shared_between_execution_and_episode_bundles():
    from cai.evidence import build_trade_memory_audit_bundle, load_session_trade_memories
    from cai.episode import build_episode_bundle

    user = _make_user()
    sig = _make_signal(direction="CE", outcome="LOSS")
    _seed_spots(24000.0, 23850.0)
    _make_execution(user, symbol="SH1", signal_id=str(sig.pk), net_pnl=-800.0,
                    exit_price_actual=90.0)

    rows = load_session_trade_memories(D, "NIFTY")
    with CaptureQueriesContext(connection) as qc:
        ex = build_trade_memory_audit_bundle(D, "NIFTY", trade_memories=rows)
        ep = build_episode_bundle(D, "NIFTY", trade_memories=rows)
    # one ledger read happened OUTSIDE the captured block; inside it we only pay
    # for signal join + state window + news + traps — no second ledger read.
    for query in qc.captured_queries:
        assert "trade_memory" not in query["sql"].lower()
    assert ex["counts"]["total"] == 1 and ep["counts"]["total"] == 1


def test_empty_session_yields_empty_bundle():
    assert _episodes()["episodes"] == []


def test_episode_detail_is_capped_but_the_session_rollup_stays_complete():
    from cai.episode import MAX_EPISODES_PER_BUNDLE

    user = _make_user()
    sig = _make_signal(direction="CE", outcome="LOSS")
    _seed_spots(24000.0, 23850.0)
    total = MAX_EPISODES_PER_BUNDLE + 3
    for i in range(total):
        _make_execution(user, symbol=f"CAP{i}", signal_id=str(sig.pk), net_pnl=-800.0,
                        exit_price_actual=90.0, closed_at=_ist_spec(D, (14, 20 + i % 9)))

    bundle = _episodes()
    assert bundle["counts"]["total"] == total
    assert len(bundle["episodes"]) == MAX_EPISODES_PER_BUNDLE
    assert bundle["episodes_truncated"] is True
    # the rollup covers EVERY episode, so capping detail never hides the session
    assert sum(bundle["recurrence"]["by_first_divergence"].values()) == total
    assert sum(bundle["recurrence"]["by_decision_quality"].values()) == total


# ── CAI integration: research-only, diagnosis-first ─────────────────────────

def test_episode_findings_are_research_only_with_no_parameter_change():
    from cai.ai_rules import _trade_episode_findings

    user = _make_user()
    sig = _make_signal(direction="CE", outcome="LOSS")
    _seed_spots(24000.0, 23850.0)
    _make_execution(user, symbol="RF1", signal_id=str(sig.pk), net_pnl=-800.0,
                    exit_price_actual=90.0)

    bundle = _episodes()
    findings = _trade_episode_findings({"index": "NIFTY", "trade_episodes": bundle})
    assert findings, "an episode with a divergence must produce a finding"
    for f in findings:
        assert f["proposed_parameter_change"] is None
        assert f["proposed_action"]["action_type"] == "RESEARCH"
        assert f["finding_type"] in (
            "EXECUTION_OBSERVATION", "DATA_QUALITY", "STRATEGY_BEHAVIOR", "MARKET_REGIME",
        )
        assert f["severity"] in ("LOW", "MEDIUM", "HIGH")
    # every finding cites an episode id, which is what activates the analytics
    # research-only policy
    for f in findings:
        assert any(str(c).startswith("episode EP-") for c in f["evidence_used"])


def test_analytics_research_only_policy_strips_episode_proposals():
    from cai.analytics import _episode_findings_research_only

    findings = [
        {
            "evidence_used": ["episode EP-0123456789ab", "first_divergence=ENTRY_TIMING"],
            "proposed_parameter_change": {"component": "entry", "action": "INCREASE"},
            "proposed_action": {"action_type": "ENGINEERING_CHANGE", "title": "widen entry"},
        },
        {
            "evidence_used": ["signal_id 12 WIN_T2"],
            "proposed_parameter_change": {"component": "regime_gate", "action": "ADD"},
            "proposed_action": {"action_type": "BACKTEST", "title": "keep me"},
        },
    ]
    out = _episode_findings_research_only(findings)
    assert out[0]["proposed_parameter_change"] is None
    assert out[0]["proposed_action"]["action_type"] == "RESEARCH"
    assert out[0]["proposed_action"]["title"] == "widen entry"   # context preserved
    # non-episode findings are untouched — the rule can only remove authority
    assert out[1]["proposed_parameter_change"] == {"component": "regime_gate", "action": "ADD"}
    assert out[1]["proposed_action"]["action_type"] == "BACKTEST"


def test_analytics_end_to_end_episode_finding_is_research_action(monkeypatch):
    import cai.analytics as analytics
    from cai import audit_engine
    from cai.models import AIFinding

    user = _make_user()
    sig = _make_signal(direction="CE", outcome="LOSS")
    _seed_spots(24000.0, 23850.0)
    _make_execution(user, symbol="E2E2", signal_id=str(sig.pk), net_pnl=-800.0,
                    exit_price_actual=90.0)

    monkeypatch.setattr(audit_engine, "detect_missed_reversals", lambda *a, **k: [])
    with override_settings(CAI_PRIMARY_PROVIDER="local", CAI_ALLOW_LOCAL_FALLBACK=False):
        runs = analytics.run_session_audit(session_date=D, index="NIFTY", trigger="MANUAL")

    assert runs[0].status == "DONE" and runs[0].provider == "rules"
    # the episode evidence actually reached the persisted bundle
    findings = AIFinding.objects.filter(audit_run_id=runs[0].pk)
    assert findings.exists()
    bundle_seen = False
    for f in findings:
        evidence = f.evidence or {}
        if "trade_episodes" in (evidence.get("bundle") or {}):
            episodes = evidence["bundle"]["trade_episodes"]["episodes"]
            assert episodes and episodes[0]["first_divergence"]["category"]
            bundle_seen = True
        # nothing executable may come out of an episode-cited finding
        for chunk in (evidence.get("evidence_used") or []):
            if str(chunk).startswith("episode EP-"):
                assert f.proposal.get("proposed_parameter_change") in (None, {})
                assert all(a.action_type == "RESEARCH" for a in f.action_items.all())
    assert bundle_seen


def test_audit_bundle_exposes_episode_evidence_to_the_ai_layer(monkeypatch):
    """The AI must SEE the episode evidence, so it can explain/hypothesise."""
    import cai.analytics as analytics
    from cai import audit_engine

    user = _make_user()
    sig = _make_signal(direction="CE", outcome="LOSS")
    _seed_spots(24000.0, 23850.0)
    _make_execution(user, symbol="AI1", signal_id=str(sig.pk), net_pnl=-800.0,
                    exit_price_actual=90.0)

    seen = {}

    def _fake_audit(bundle):
        seen["episodes"] = bundle.get("trade_episodes", {}).get("episodes")
        return {"provider": "test", "model": "none", "text": "t"}, []

    monkeypatch.setattr(audit_engine, "detect_missed_reversals", lambda *a, **k: [])
    monkeypatch.setattr(analytics.ai_service, "audit_session_bundle", _fake_audit)
    analytics.run_session_audit(session_date=D, index="NIFTY", trigger="MANUAL")

    assert seen["episodes"], "trade_episodes must be part of the AI input bundle"
    ep = seen["episodes"][0]
    for key in ("identity", "expectation", "actual", "expected_vs_actual", "timeline",
                "first_divergence", "decision_quality", "root_cause_candidates",
                "news_trap", "recurrence_dimensions", "unknowns"):
        assert key in ep, key


# ── Defect 1: unknown option type must not become a fabricated side ─────────

def _premium_row(ep, dimension="option_premium_response"):
    return next(r for r in ep["expected_vs_actual"] if r["dimension"] == dimension)


@pytest.mark.parametrize(
    "trade_type, expected_side, expected_result",
    [
        ("CE", "UP", "MATCH"),          # CE wants the premium UP  → it rose
        ("PE", "DOWN", "DIVERGENCE"),   # PE wants the premium DOWN → it rose
        (None, None, "UNKNOWN"),
        ("", None, "UNKNOWN"),
        ("FUT", None, "UNKNOWN"),       # futures leg: no option direction
        ("XX", None, "UNKNOWN"),        # unrecognised code
        ("ce", None, "UNKNOWN"),        # case is not normalised into a side
        (" CE ", None, "UNKNOWN"),      # padded code is not normalised either
    ],
)
def test_option_premium_response_uses_canonical_side_or_unknown(trade_type, expected_side,
                                                               expected_result):
    """CE→UP, PE→DOWN, everything else UNKNOWN.  Never an assumed put."""
    from cai.episode import _expected_vs_actual

    class _TM:
        def __init__(self, tt):
            self.trade_type = tt
            self.entry_price_actual = 100.0
            self.sl_price_requested = 80.0
            self.exit_reason = "TARGET"

    # premium RISES +30% in every case, so only a wrong side can turn it green.
    comparisons = _expected_vs_actual(
        _TM(trade_type), None, {}, "UP", 24000.0, 24200.0, 30.0, {},
    )
    row = _premium_row({"expected_vs_actual": comparisons})
    assert row["result"] == expected_result, (trade_type, row)
    if expected_side is None:
        assert row["expected"] == "UNKNOWN"
        assert "no defined direction semantics" in row["note"]
    else:
        assert row["actual"] == "+30.00%"


def test_unknown_option_type_can_never_create_a_false_premium_divergence():
    """The exact defect: a non-CE leg used to be scored as DOWN, so a rising
    premium read as DIVERGENCE.  Every unsupported type must now be UNKNOWN."""
    from cai.episode import _expected_vs_actual

    class _TM:
        def __init__(self, tt):
            self.trade_type = tt
            self.entry_price_actual = 100.0
            self.sl_price_requested = 80.0
            self.exit_reason = "TARGET"

    for bad in (None, "", "FUT", "XX", "ce", "CE ", "XYZ", "fut"):
        for move in (30.0, -30.0, 0.0):
            row = _premium_row({
                "expected_vs_actual": _expected_vs_actual(
                    _TM(bad), None, {}, "UP", 24000.0, 24200.0, move, {},
                )
            })
            assert row["result"] == "UNKNOWN", (bad, move, row)
            assert "premium moved" not in str(row["expected"])


def test_first_wrong_side_returns_none_for_an_undefined_traded_side():
    """The same assumption in the crossing scan: a rising underlying must not be
    reported as having crossed against a side that was never recorded."""
    from cai.episode import _first_wrong_side, MarketStateContext

    _make_state("NIFTY", _ist_spec(D, (9, 20)), 24000.0)
    _make_state("NIFTY", _ist_spec(D, (11, 0)), 24500.0)   # rising
    ctx = MarketStateContext.load("NIFTY", _ist_spec(D, (9, 0)), _ist_spec(D, (15, 0)))

    def _crossed(tt):
        return _first_wrong_side(ctx, 24000.0, tt,
                                 _ist_spec(D, (9, 25)), _ist_spec(D, (14, 30)))

    # the underlying ROSE to 24500, so only a put leg is contradicted
    assert _crossed("PE") == _ist_spec(D, (11, 0))
    assert _crossed("CE") is None
    # an undefined side must never be scored as "down"
    for bad in (None, "", "FUT", "XX", "ce"):
        assert _crossed(bad) is None, bad


def test_unknown_option_type_is_surfaced_as_an_episode_unknown():
    user = _make_user()
    sig = _make_signal(direction="CE", outcome="LOSS")
    _seed_spots(24000.0, 23850.0)
    _make_execution(user, symbol="UNK1", trade_type="FUT", signal_id=str(sig.pk),
                    net_pnl=-800.0, exit_price_actual=90.0)

    ep = _only_episode()
    assert any("not CE/PE" in u for u in ep["unknowns"]), ep["unknowns"]
    assert _premium_row(ep)["result"] == "UNKNOWN"
    # no premium-decay root cause may be manufactured from an undefined side
    types = {c["type"] for c in ep["root_cause_candidates"]}
    assert "PREMIUM_DECAY" not in types


def test_classifier_and_episode_share_one_option_type_direction_mapping():
    """The episode engine must not re-implement the classifier's mapping."""
    from mbie.trade_memory.outcomes import option_type_direction
    from cai.episode import _side_label

    for tt in ("CE", "PE", None, "", "FUT", "XX", "ce", " CE "):
        canonical = option_type_direction(tt)
        assert canonical == {"CE": "UP", "PE": "DOWN"}.get(tt)
        assert _side_label(canonical) == (canonical or "UNKNOWN")


def test_classifier_outcome_is_unchanged_for_unsupported_option_types():
    """The protected classifier keeps its exact semantics after the refactor."""
    from mbie.trade_memory.outcomes import classify_trade_outcome

    user = _make_user()
    _seed_spots(24000.0, 24150.0)   # spot RISES
    # trade_type is a NOT NULL CharField, so the "missing" case is an empty string
    cases = (("CE", 500.0, "WIN"), ("PE", -500.0, "LOSS"),
             ("FUT", 500.0, "UNKNOWN"), ("", 500.0, "UNKNOWN"))
    for tt, pnl, expect in cases:
        mem = _make_execution(user, symbol=f"CLF{tt or 'EMPTY'}", trade_type=tt,
                              net_pnl=pnl, exit_price_actual=110.0)
        out = classify_trade_outcome(mem)
        assert out["outcome"] == expect, (tt, out)
        if tt not in ("CE", "PE"):
            assert out["direction_correct"] is None
            assert any("Unsupported option type" in u for u in out["unknowns"]), out
        elif tt == "CE":
            assert out["direction_correct"] is True
        else:
            assert out["direction_correct"] is False


# ── Defect 2: finding population vs displayed sample ────────────────────────

def test_truncated_episode_finding_counts_use_the_full_population():
    """10 episodes, display cap 6 → finding text says 10, sample says 6,
    recurrence says 10, episodes_truncated True.  Text must never imply the
    displayed sample is the whole population."""
    from cai.ai_rules import _trade_episode_findings
    from cai.episode import MAX_EPISODES_PER_BUNDLE

    user = _make_user()
    sig = _make_signal(direction="CE", outcome="LOSS")
    _seed_spots(24000.0, 23850.0)
    total = 10
    assert MAX_EPISODES_PER_BUNDLE == 6
    for i in range(total):
        _make_execution(user, symbol=f"TRUNC{i}", signal_id=str(sig.pk), net_pnl=-800.0,
                        exit_price_actual=90.0, closed_at=_ist_spec(D, (14, 20 + i % 9)))

    bundle = _episodes()
    assert bundle["counts"]["total"] == total
    assert len(bundle["episodes"]) == MAX_EPISODES_PER_BUNDLE
    assert bundle["episodes_truncated"] is True
    population = sum(bundle["recurrence"]["by_first_divergence"].values())
    assert population == total

    findings = _trade_episode_findings({"index": "NIFTY", "trade_episodes": bundle})
    divergence_findings = [
        f for f in findings if f["finding_type"] in ("EXECUTION_OBSERVATION", "MARKET_REGIME",
                                                     "DATA_QUALITY")
    ]
    assert divergence_findings
    for f in divergence_findings:
        assert f["episode_population"] == total, f
        assert f["episode_sample_shown"] <= MAX_EPISODES_PER_BUNDLE, f
        assert f["episode_sample_truncated"] is True, f
        blob = " ".join(f["evidence_used"]) + f["summary"] + f["title"]
        # the full population is stated…
        assert f"in {total} episode(s)" in blob, blob
        # …and the stale "in 6 episode(s)" reading of the sample is gone
        assert "first_divergence=%s in 6 episode(s)" % \
            f["title"].split()[-1] not in blob or "capped sample" in blob
        # the sample is explicitly labelled as NOT the population
        assert "capped sample" in blob, blob
        assert "NOT the whole population" in blob, blob


def test_non_truncated_episode_findings_report_matching_counts():
    from cai.ai_rules import _trade_episode_findings

    user = _make_user()
    sig = _make_signal(direction="CE", outcome="LOSS")
    _seed_spots(24000.0, 23850.0)
    for i in range(3):
        _make_execution(user, symbol=f"NT{i}", signal_id=str(sig.pk), net_pnl=-800.0,
                        exit_price_actual=90.0, closed_at=_ist_spec(D, (14, 20 + i)))

    bundle = _episodes()
    assert bundle["episodes_truncated"] is False
    assert len(bundle["episodes"]) == bundle["counts"]["total"] == 3

    findings = _trade_episode_findings({"index": "NIFTY", "trade_episodes": bundle})
    for f in findings:
        if "episode_population" in f:
            assert f["episode_population"] == f["episode_sample_shown"] == 3, f
            assert f["episode_sample_truncated"] is False, f
            blob = " ".join(f["evidence_used"])
            assert "in 3 episode(s)" in blob, blob
            assert "capped sample" not in blob, blob


def test_is_recurring_is_not_triggered_by_display_capping_alone():
    """10 identical episodes of one category IS recurring; one episode of a
    category is not, even though the rollup/sample gap once implied it."""
    from cai.ai_rules import _trade_episode_findings

    def _finding(findings, category="UNDERLYING_DIRECTION"):
        return next(
            f for f in findings
            if f.get("episode_population") is not None
            and f["title"].endswith(f"{category} on NIFTY")
        )

    def _ep(category):
        return {"episode_id": f"EP-{category}", "first_divergence": {"category": category},
                "identity": {"signal_linkage": "LINKED"}}

    def _structured(total, episodes, population):
        return {
            "index": "NIFTY",
            "trade_episodes": {
                "index": "NIFTY",
                "counts": {"total": total},
                "episodes": episodes,
                "episodes_truncated": total > len(episodes),
                "recurrence": {
                    "by_first_divergence": {"SIGNAL_DIRECTION": population},
                    "by_decision_quality": {},
                    "by_exit_reason": {},
                },
            },
        }

    # one episode, category seen once → not recurring
    one = _trade_episode_findings(_structured(1, [_ep("SIGNAL_DIRECTION")], 1))
    f = _finding(one, "SIGNAL_DIRECTION")
    assert f["is_recurring"] is False, f
    assert f["episode_population"] == 1 and f["episode_sample_shown"] == 1

    # six displayed of ten total, all one category → recurring (genuinely >1)
    six = _trade_episode_findings(_structured(10, [_ep("SIGNAL_DIRECTION")] * 6, 10))
    f = _finding(six, "SIGNAL_DIRECTION")
    assert f["is_recurring"] is True, f
    assert f["episode_population"] == 10 and f["episode_sample_shown"] == 6
    assert f["episode_sample_truncated"] is True, f


# ── Defect 3: MarketStateContext window-edge equivalence ────────────────────

def _canonical_before(target):
    from mbie.models import HistoricalMarketState

    return HistoricalMarketState.get_latest_before("NIFTY", target)


def test_latest_before_resolves_a_state_immediately_before_the_window():
    """A. The defect: canonical returns a genuine earlier state, the window-only
    reader returned None.  The boundary row now resolves it."""
    from cai.episode import MarketStateContext

    _make_state("NIFTY", _ist_spec(D, (8, 45)), 23800.0)
    pre = _make_state("NIFTY", _ist_spec(D, (9, 20)), 24000.0)
    _make_state("NIFTY", _ist_spec(D, (14, 25)), 24150.0)

    ctx = MarketStateContext.load("NIFTY", _ist_spec(D, (10, 0)), _ist_spec(D, (15, 0)))
    assert len(ctx) == 1, "only the 14:25 state is inside the window"
    # the boundary row is the newest state strictly before the window
    assert ctx._boundary is not None and ctx._boundary.pk == pre.pk

    target = _ist_spec(D, (9, 30))
    expected = _canonical_before(target)
    actual = ctx.latest_before(target)
    assert expected is not None and expected.pk == pre.pk
    assert actual is not None and actual.pk == pre.pk
    # a target strictly after the boundary row but before the window still
    # resolves identically; a target *before* the boundary row is the one
    # documented limit (the reader does not walk back a second step)
    after = _ist_spec(D, (9, 25))
    assert ctx.latest_before(after).pk == _canonical_before(after).pk
    before = _ist_spec(D, (9, 0))
    assert ctx.latest_before(before) is None
    assert _canonical_before(before) is not None


def test_latest_before_state_exactly_at_the_window_boundary():
    """B. A state exactly at the window start IS in the window (inclusive)."""
    from cai.episode import MarketStateContext

    edge = _make_state("NIFTY", _ist_spec(D, (10, 0)), 23900.0)
    _make_state("NIFTY", _ist_spec(D, (11, 0)), 24000.0)
    ctx = MarketStateContext.load("NIFTY", _ist_spec(D, (10, 0)), _ist_spec(D, (15, 0)))

    target = _ist_spec(D, (10, 30))
    got = ctx.latest_before(target)
    assert got is not None and got.pk == edge.pk
    assert got.pk == _canonical_before(target).pk
    # the boundary query is strictly <, so the edge row itself is not duplicated
    assert ctx._boundary is None or ctx._boundary.pk != edge.pk


def test_latest_before_state_inside_the_window():
    """C. Ordinary in-window lookup is unchanged."""
    from cai.episode import MarketStateContext

    _make_state("NIFTY", _ist_spec(D, (9, 20)), 24000.0)
    inner = _make_state("NIFTY", _ist_spec(D, (11, 0)), 24050.0)
    _make_state("NIFTY", _ist_spec(D, (14, 25)), 24150.0)
    ctx = MarketStateContext.load("NIFTY", _ist_spec(D, (8, 0)), _ist_spec(D, (15, 0)))

    target = _ist_spec(D, (12, 0))
    got = ctx.latest_before(target)
    assert got.pk == inner.pk == _canonical_before(target).pk


def test_latest_before_returns_none_when_no_earlier_state_exists():
    """D. No earlier state anywhere → None, not a boundary guess."""
    from cai.episode import MarketStateContext

    _make_state("NIFTY", _ist_spec(D, (9, 20)), 24000.0)
    ctx = MarketStateContext.load("NIFTY", _ist_spec(D, (8, 0)), _ist_spec(D, (15, 0)))
    assert _canonical_before(_ist_spec(D, (8, 30))) is None
    assert ctx.latest_before(_ist_spec(D, (8, 30))) is None


def test_latest_before_never_reads_a_state_at_or_after_the_anchor():
    """E. No look-ahead: a later state inside the window must not be returned
    for an earlier anchor."""
    from cai.episode import MarketStateContext

    pre = _make_state("NIFTY", _ist_spec(D, (8, 45)), 23800.0)
    _make_state("NIFTY", _ist_spec(D, (12, 0)), 24500.0)
    ctx = MarketStateContext.load("NIFTY", _ist_spec(D, (10, 0)), _ist_spec(D, (15, 0)))

    for spec in ((8, 46), (9, 0), (10, 0), (10, 30), (11, 59)):
        target = _ist_spec(D, spec)
        got = ctx.latest_before(target)
        canonical = _canonical_before(target)
        assert (got is None) == (canonical is None), spec
        if got is not None:
            assert got.pk == canonical.pk, spec
        if got is not None:
            assert got.timestamp < target, f"look-ahead at {spec}: {got.timestamp} >= {target}"

    # a target strictly between the boundary row and the window start gets the
    # boundary row, never the in-window state that follows it
    target = _ist_spec(D, (10, 30))
    assert ctx.latest_before(target).pk == pre.pk


def test_latest_before_target_before_the_boundary_row_never_reads_forward():
    """No look-ahead across the boundary: a target earlier than the newest
    pre-window state must not be answered with a state from its own future.

    This is also the ONE documented limit of the bounded reader: it does not walk
    further back than the single boundary row, so a target earlier than that row
    yields None where the unbounded canonical reader would find an even older
    state.  Unreachable for real anchors (the window is built from the anchors
    themselves, less a 2-hour buffer, so every anchor is later than the boundary
    row) and strictly safer than querying backwards without bound.
    """
    from cai.episode import MarketStateContext

    older = _make_state("NIFTY", _ist_spec(D, (7, 0)), 23700.0)
    _make_state("NIFTY", _ist_spec(D, (8, 45)), 23800.0)   # boundary row
    _make_state("NIFTY", _ist_spec(D, (12, 0)), 24500.0)
    ctx = MarketStateContext.load("NIFTY", _ist_spec(D, (10, 0)), _ist_spec(D, (15, 0)))

    # a target after the boundary row resolves exactly like the canonical reader
    target = _ist_spec(D, (10, 30))
    got = ctx.latest_before(target)
    assert got is not None and got.timestamp < target
    assert got.pk == _canonical_before(target).pk

    # a target before the boundary row: the bounded reader stops (documented
    # limit) and never looks ahead, where canonical would walk further back
    early = _ist_spec(D, (8, 30))
    assert ctx.latest_before(early) is None
    assert _canonical_before(early).pk == older.pk
    assert ctx.latest_before(_ist_spec(D, (6, 0))) is None


def test_latest_before_is_equivalent_to_canonical_across_a_dense_grid():
    """F. Multiple anchors, deterministic, and identical to the canonical reader
    everywhere equivalence is claimed (target strictly after the boundary row
    and at or before the window end)."""
    from cai.episode import MarketStateContext

    grid = ((7, 30), (8, 0), (8, 45), (9, 20), (10, 0), (11, 0), (14, 25))
    for h, m in grid:
        _make_state("NIFTY", _ist_spec(D, (h, m)), 24000.0 + h)

    targets = ((7, 0), (7, 30), (8, 30), (8, 45), (9, 0), (9, 20), (10, 30),
               (11, 0), (12, 0), (14, 25), (14, 26), (15, 0))
    for start, end in (((10, 0), (15, 0)), ((9, 0), (15, 0)), ((8, 0), (15, 0))):
        ctx = MarketStateContext.load("NIFTY", _ist_spec(D, start), _ist_spec(D, end))
        floor = ctx._boundary
        for h, m in targets:
            target = _ist_spec(D, (h, m))
            actual = ctx.latest_before(target)
            # never a look-ahead, in any case
            if actual is not None:
                assert actual.timestamp < target, ("look-ahead", start, h, m)
            reachable = (
                (floor is None or target > floor.timestamp)
                and target <= _ist_spec(D, end)
            )
            if not reachable:
                continue
            expected = _canonical_before(target)
            assert (expected is None) == (actual is None), (start, h, m)
            if expected is not None:
                assert expected.pk == actual.pk, (start, h, m)
        # repeated lookups are stable
        first = [ctx.latest_before(_ist_spec(D, s)) for s in ((9, 0), (10, 30), (12, 0))]
        second = [ctx.latest_before(_ist_spec(D, s)) for s in ((9, 0), (10, 30), (12, 0))]
        assert [r.pk if r else None for r in first] == [r.pk if r else None for r in second]


def test_every_real_anchor_is_inside_the_equivalence_span():
    """The property that makes the documented limit unreachable: the window is
    built from the anchors less a 2-hour buffer, so every anchor is strictly
    later than the boundary row and therefore fully equivalent."""
    from cai.episode import MarketStateContext, _session_state_window
    from cai.evidence import classify_execution, load_session_trade_memories, _linked_signals

    for h, m in ((7, 0), (8, 0), (9, 20), (11, 0), (14, 25)):
        _make_state("NIFTY", _ist_spec(D, (h, m)), 24000.0 + h)

    user = _make_user()
    sig = _make_signal(direction="CE", outcome="LOSS", at=(9, 15))
    for i in range(3):
        _make_execution(user, symbol=f"SPAN{i}", signal_id=str(sig.pk), net_pnl=-800.0,
                        exit_price_actual=90.0, closed_at=_ist_spec(D, (14, 20 + i)))

    rows = load_session_trade_memories(D, "NIFTY")
    signals = _linked_signals(rows, "NIFTY", full=True)
    start, end = _session_state_window(rows, signals)
    ctx = MarketStateContext.load("NIFTY", start, end)

    anchors = []
    for tm in rows:
        anchors += [getattr(tm, a) for a in
                    ("timestamp_requested", "timestamp_executed", "timestamp_closed")]
        anchors.append(signals.get(int(tm.signal_id)).generated_at if tm.signal_id else None)
    anchors = [a for a in anchors if a]

    for a in anchors:
        assert a <= end, (a, end)
        floor = ctx._boundary
        assert floor is None or a > floor.timestamp, (a, floor.timestamp if floor else None)
        expected = _canonical_before(a)
        actual = ctx.latest_before(a)
        assert (expected is None) == (actual is None), a
        if expected is not None:
            assert expected.pk == actual.pk, a
    # the signal anchor is inside the window, so before_signal resolves
    assert ctx.latest_before(sig.generated_at) is not None


def test_episode_before_signal_snapshot_sees_a_state_for_an_early_signal():
    """End-to-end: a signal published hours before its execution is still an
    anchor the episode reads.  The window is built from the anchors themselves,
    so the 'before_signal' lookup lands inside the preload and resolves — instead
    of reporting 'no market state before this instant' for a state that exists."""
    user = _make_user()
    _make_state("NIFTY", _ist_spec(D, (8, 45)), 23800.0)   # before the signal
    _make_state("NIFTY", _ist_spec(D, (9, 20)), 24000.0)   # after the signal
    _make_state("NIFTY", _ist_spec(D, (14, 25)), 24150.0)
    sig = _make_signal(direction="CE", outcome="LOSS", at=(9, 15))
    # execution is hours after the signal — the case that fell outside the old
    # execution-only window
    _make_execution(user, symbol="EDGE1", signal_id=str(sig.pk), net_pnl=-800.0,
                    exit_price_actual=90.0, timestamp_executed=_ist_spec(D, (13, 0)),
                    timestamp_requested=_ist_spec(D, (13, 0)))

    ep = _only_episode()
    before = ep["market_state"]["before_signal"]
    assert before["available"] is True, before
    assert before["at"].startswith("08:45"), before
    assert before["ltp"] == 23800.0, before
    # the canonical reader agrees
    assert _canonical_before(sig.generated_at).timestamp == \
        _ist_spec(D, (8, 45))


def test_market_state_context_costs_two_queries_for_one_five_and_ten_executions():
    """Constant per-session cost, reported for 1 / 5 / 10 executions."""
    from cai.episode import MarketStateContext
    from cai.evidence import load_session_trade_memories

    user = _make_user()
    _seed_spots(24000.0, 23850.0)
    _make_execution(user, symbol="CN0")
    counts = {}
    for target_n in (1, 5, 10):
        while len(load_session_trade_memories(D, "NIFTY")) < target_n:
            have = len(load_session_trade_memories(D, "NIFTY"))
            _make_execution(user, symbol=f"CN{target_n}_{have}",
                            closed_at=_ist_spec(D, (14, 20 + have % 9)))
        rows = load_session_trade_memories(D, "NIFTY")
        assert len(rows) == target_n
        with CaptureQueriesContext(connection) as qc:
            MarketStateContext.load("NIFTY", *_window(rows))
        counts[target_n] = len(qc.captured_queries)
    assert counts == {1: 2, 5: 2, 10: 2}, counts
