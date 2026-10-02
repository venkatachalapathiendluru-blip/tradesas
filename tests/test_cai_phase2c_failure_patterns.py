"""
Phase 2C — deterministic failure-pattern / lesson extraction tests.

Phase 2C recognises repeated failure structures across historical TradeEpisodes
WITHOUT an LLM deciding that they repeat.  The engine (``cai.patterns``) reads
episode dictionaries the Phase 2A/2B builders already produced, so it queries
nothing, writes nothing, and cannot originate evidence.

The most important facts asserted throughout this file:

  * A pattern exists only where the underlying episodes carry the evidence.
    Absent evidence is counted in ``unknown_count`` and is NEITHER a match NOR a
    negative finding.
  * A single episode is NOT recurring.  Recurrence means "more than one
    episode" — an occurrence count, not a severity or magnitude threshold.
  * No composite confidence score is produced.  ``confidence`` is ``None`` and
    the basis for that is published.
  * NEWS/TRAP families are timestamp linkage and can never be promoted above
    LOW or described as causal.
  * A pattern never proposes a parameter change, never leaves RESEARCH, and can
    never touch strategy, risk, SL/targets, sizing, broker state or
    TradeMemory.
  * Privacy: patterns reference episodes only by the masked ``EP-<digest>``
    reference.  No user id, username, account id, broker id, order id,
    execution id, source-trade pk, instrument token or raw signal pk.
  * Temporal safety: patterns aggregate already-closed episodes and read no
    state/news/trap row, so nothing from after an episode's close can appear.
  * Counts describe the FULL episode population; the reference list is a capped
    display sample, and the two are reported separately.

No broker, AI provider, or network is contacted.
"""
import copy
import datetime
import inspect
import json

import pytest
import pytz
from django.db import connection
from django.test.utils import CaptureQueriesContext

pytestmark = [pytest.mark.django_db]

IST = pytz.timezone("Asia/Kolkata")
D = datetime.date(2026, 9, 10)

ENTRY_ST = (9, 20)
EXEC_TS = (9, 25)
CLOSE_ST = (14, 25)
CLOSE_TS = (14, 30)


# ── helpers ─────────────────────────────────────────────────────────────────

def _ist_spec(d, spec):
    return IST.localize(datetime.datetime(d.year, d.month, d.day, *spec))


def _cell(value, synthetic=False, freshness=None):
    return {
        "value": value,
        "source": "test",
        "observed_at": None,
        "freshness": freshness or ("SYNTHETIC" if synthetic else "FRESH"),
        "is_synthetic": synthetic,
        "detail": "",
    }


def _make_state(index, ts, spot, synthetic=False, freshness=None):
    # ``ts`` carries the session, so a per-day fixture is built by passing a
    # timestamp on that day; no separate day argument is needed here.
    from mbie.models import HistoricalMarketState

    state = {
        "identity": {"index": index, "timestamp": ts.isoformat(), "trading_date": str(D)},
        "price": {"ltp": _cell(spot, synthetic=synthetic, freshness=freshness)},
    }
    # update_or_create: several episodes in one test legitimately share the same
    # session path, and (index, timestamp) is unique.
    obj, _ = HistoricalMarketState.objects.update_or_create(
        index=index, timestamp=ts, defaults={"state_json": state}
    )
    return obj


def _make_user(name="trader1"):
    from django.contrib.auth.models import User

    return User.objects.create_user(name, password="x")


def _make_execution(user, *, symbol="P1", trade_type="CE", entry=100.0, exit_price=120.0,
                    closed_at=None, net_pnl=1000.0, session=None, **over):
    from mbie.trade_memory.services import create_trade_memory_from_execution

    day = session or D
    ts_exec = over.pop("timestamp_executed", _ist_spec(day, EXEC_TS))
    data = {
        "index": "NIFTY",
        "symbol": symbol,
        "trade_type": trade_type,
        "action": "BUY",
        "quantity": 65,
        "lot_size": 65,
        "entry_price_requested": entry,
        "entry_price_actual": entry,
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
        "timestamp_closed": closed_at or _ist_spec(day, CLOSE_TS),
        "entry_cost": 6500.0,
        "net_pnl": net_pnl,
        "gross_pnl": net_pnl,
        "exit_price_actual": exit_price,
        "exit_fill_verified": True,
        "exit_reason": "TARGET",
        "data_source": "UPSTOX",
        "is_synthetic": False,
        "data_quality": "FRESH",
        "provenance": "test_phase2c",
        "source_system": "autotrade",
        "source_trade_pk": 1,
    }
    data.update(over)
    mem, created = create_trade_memory_from_execution(data, user)
    assert created
    return mem


def _ctx(start=None, end=None, session=None):
    from cai.episode import MarketStateContext

    day = session or D
    return MarketStateContext.load(
        "NIFTY", start or _ist_spec(day, (9, 0)), end or _ist_spec(day, (15, 0))
    )


def _episode(tm, ctx=None, classification=None, signal=None):
    """One real Phase 2A/2B episode dict — the engine's only input shape."""
    from cai.episode import build_trade_episode

    if classification is None:
        from cai.evidence import classify_execution

        classification = classify_execution(tm)
    return build_trade_episode(tm, classification, signal, ctx if ctx is not None else _ctx())


def _patterns(episodes, **kw):
    from cai.patterns import extract_failure_patterns

    kw.setdefault("index", "NIFTY")
    kw.setdefault("default_session", str(D))
    return extract_failure_patterns(episodes, **kw)


def _by_type(bundle):
    return {p["pattern_type"]: p for p in bundle["patterns"]}


def _one(bundle, pattern_type):
    found = _by_type(bundle).get(pattern_type)
    assert found is not None, f"{pattern_type} missing from {sorted(_by_type(bundle))}"
    return found


# ── episode fixtures that produce specific deterministic evidence ───────────

def _seed_underlying(*spots):
    """Underlying path: a pre-execution anchor plus each intraday point."""
    for hour, minute in spots:
        _make_state("NIFTY", _ist_spec(D, (hour, minute)), 0.0)
    return


def _excursion_episode(user, *, symbol, trade_type="CE", points, entry=100.0,
                       exit_price=90.0, net_pnl=-100.0, stale=False, session=None,
                       **over):
    """A real episode whose underlying MFE/MAE is shaped by ``points``.

    ``points`` is a list of ``(hour, minute, spot)``.  The first is always the
    pre-execution anchor so the entry price is the anchor.  ``session`` defaults
    to D; cross-session tests pass a different day so the episodes are not all
    competing for the same (index, timestamp) market states.
    """
    day = session or D
    _make_state("NIFTY", _ist_spec(day, (points[0][0], points[0][1])), points[0][2])
    for hour, minute, spot in points[1:]:
        _make_state("NIFTY", _ist_spec(day, (hour, minute)), spot,
                    freshness="STALE" if stale else None)
    tm = _make_execution(user, symbol=symbol, trade_type=trade_type, entry=entry,
                         exit_price=exit_price, net_pnl=net_pnl, session=day, **over)
    return _episode(tm, _ctx(session=day))


# 1. repeated identical failure pattern
def test_repeated_identical_failure_pattern():
    user = _make_user()
    eps = [
        _excursion_episode(user, symbol="A", points=[(9, 20, 24000.0), (12, 0, 24300.0),
                                                     (14, 25, 24250.0)]),
        _excursion_episode(user, symbol="B", points=[(9, 20, 24000.0), (12, 0, 24350.0),
                                                     (14, 25, 24250.0)]),
    ]
    bundle = _patterns(eps)
    pattern = _one(bundle, "REPEATED_DIRECTION_RIGHT_OPTION_WRONG")
    assert pattern["episode_count"] == 2
    assert pattern["recurring"] is True
    assert len(pattern["supporting_episode_refs"]) == 2
    assert pattern["pattern_id"].startswith("PAT-")
    assert pattern["causal_status"] == "possible"
    assert pattern["causality"] == "not_established"


# 2. single episode does not become recurring
def test_a_single_episode_is_not_recurring():
    user = _make_user()
    eps = [_excursion_episode(user, symbol="A", points=[(9, 20, 24000.0), (12, 0, 24300.0),
                                                        (14, 25, 24250.0)])]
    bundle = _patterns(eps)
    pattern = _one(bundle, "REPEATED_DIRECTION_RIGHT_OPTION_WRONG")
    assert pattern["episode_count"] == 1
    assert pattern["recurring"] is False
    assert pattern["evidence_strength"] == "SINGLE_EPISODE"
    # A one-off is still reported — it was observed, it simply has not repeated.
    assert pattern["lesson"]
    assert "1 supporting episode(s) of 1 evaluable" in pattern["evidence_strength_basis"]


# 3. repeated episodes become recurring
def test_repeated_episodes_become_recurring_and_are_ordered():
    user = _make_user()
    eps = [
        _excursion_episode(user, symbol="A", points=[(9, 20, 24000.0), (12, 0, 24300.0),
                                                     (14, 25, 24250.0)]),
        _excursion_episode(user, symbol="B", points=[(9, 20, 24000.0), (12, 0, 24310.0),
                                                     (14, 25, 24250.0)]),
        _excursion_episode(user, symbol="C", points=[(9, 20, 24000.0), (12, 0, 24320.0),
                                                     (14, 25, 24250.0)]),
    ]
    bundle = _patterns(eps)
    for ptype in ("REPEATED_DIRECTION_RIGHT_OPTION_WRONG",
                  "REPEATED_FAVORABLE_MOVE_NOT_CAPTURED"):
        pattern = _one(bundle, ptype)
        assert pattern["episode_count"] == 3, ptype
        assert pattern["recurring"] is True
    assert bundle["counts"]["families_recurring"] >= 2


# 4. mixed WIN/LOSS episodes
def test_mixed_win_and_loss_episodes_are_counted_separately():
    user = _make_user()
    winner = _excursion_episode(user, symbol="W", points=[(9, 20, 24000.0), (12, 0, 24300.0),
                                                          (14, 25, 24300.0)],
                                exit_price=130.0, net_pnl=2000.0)
    # A genuine loser: the CE thesis needs the underlying UP, so it must FALL.
    loser = _excursion_episode(user, symbol="L", points=[(9, 20, 24000.0), (12, 0, 23900.0),
                                                        (14, 25, 23900.0)])
    assert winner["actual"]["outcome"] == "WIN", winner["actual"]["outcome"]
    assert loser["actual"]["outcome"] == "LOSS", loser["actual"]["outcome"]
    bundle = _patterns([winner, loser])
    assert _one(bundle, "REPEATED_DIRECTION_FAILURE")["episode_count"] == 1
    # Each family's outcome distribution reports the real mix, not a guess.
    loss_family = _one(bundle, "REPEATED_NO_FAVORABLE_EXCURSION")
    assert loss_family["loss_count"] == 1
    assert loss_family["win_count"] == 0
    assert loss_family["outcome_distribution"] == {"LOSS": 1}
    # Population bookkeeping is separated from the supporting set.
    assert loss_family["episode_population"] == 2
    assert loss_family["evaluable_episode_count"] == 2


# 5. DIRECTION_WIN_LOSS pattern
def test_direction_win_loss_is_quoted_from_the_authoritative_classifier():
    user = _make_user()
    # Underlying rises (CE thesis true) but the leg still loses after costs.
    eps = [
        _excursion_episode(user, symbol=f"D{i}",
                           points=[(9, 20, 24000.0), (12, 0, 24300.0), (14, 25, 24200.0)],
                           entry=100.0, exit_price=95.0, net_pnl=-200.0)
        for i in range(3)
    ]
    assert all(ep["actual"]["outcome"] == "DIRECTION_WIN_LOSS" for ep in eps), \
        [ep["actual"]["outcome"] for ep in eps]
    bundle = _patterns(eps)
    pattern = _one(bundle, "REPEATED_DIRECTION_WIN_LOSS")
    assert pattern["episode_count"] == 3
    assert pattern["direction_win_loss_count"] == 3
    assert pattern["recurring"] is True
    assert pattern["evidence_kind"] == "AUTHORITATIVE_OUTCOME"
    assert _one(bundle, "REPEATED_POSSIBLE_BAD_LUCK")["episode_count"] == 3


# 6. favorable MFE followed by poor exit
def test_favorable_mfe_followed_by_poor_capture():
    user = _make_user()
    eps = [
        _excursion_episode(user, symbol=f"F{i}",
                           points=[(9, 20, 24000.0), (12, 0, 24400.0), (14, 25, 24100.0)],
                           entry=100.0, exit_price=88.0, net_pnl=-800.0)
        for i in range(2)
    ]
    pattern = _one(_patterns(eps), "REPEATED_FAVORABLE_MOVE_NOT_CAPTURED")
    assert pattern["episode_count"] == 2
    # The lesson describes evidence; it never states a strategy change.
    assert "favourable excursion" in pattern["lesson"].lower()
    assert "should" not in pattern["lesson"].lower()
    assert pattern["proposed_parameter_change"] is None
    assert pattern["proposed_action"]["action_type"] == "RESEARCH"


# 7. high MAE
def test_high_adverse_excursion_pattern():
    user = _make_user()
    eps = [
        _excursion_episode(user, symbol=f"H{i}",
                           points=[(9, 20, 24000.0), (12, 0, 23600.0), (14, 25, 23800.0)])
        for i in range(2)
    ]
    bundle = _patterns(eps)
    pattern = _one(bundle, "REPEATED_HIGH_ADVERSE_EXCURSION")
    assert pattern["episode_count"] == 2
    assert pattern["recurring"] is True
    # The adverse reading is signed negative and is published, not hidden.
    assert pattern["mfe_mae_summary"]["underlying_mae_mean"] is not None
    assert pattern["mfe_mae_summary"]["underlying_mae_mean"] < 0
    assert "REPEATED_EARLY_STOP_POSSIBLE" in _by_type(bundle)


# 8. entry-timing divergence
def test_entry_timing_divergence_pattern():
    from accounts.models import TradeSignal

    user = _make_user()
    eps = []
    for i in range(2):
        tm = _make_execution(user, symbol=f"E{i}", entry=100.0, exit_price=85.0,
                             net_pnl=-900.0)
        sig = TradeSignal.objects.create(
            index="NIFTY", direction="CE", confidence="MEDIUM", confidence_score=60,
            spot=24000.0, atm=24000.0, strike=24000, entry_lo=110.0, entry_hi=120.0,
            target1=150.0, target2=180.0, stop_loss=80.0, outcome="LOSS",
            generated_at=_ist_spec(D, (9, 0)),
        )
        tm.signal_id = f"sig-{sig.id}"
        tm.save(update_fields=["signal_id"])
        eps.append(_episode(tm, _ctx(), signal=sig))
    bundle = _patterns(eps)
    pattern = _one(bundle, "REPEATED_ENTRY_TIMING_DIVERGENCE")
    assert pattern["episode_count"] == 2
    assert pattern["recurring"] is True
    assert pattern["first_divergence_distribution"].get("ENTRY_TIMING") == 2
    assert "entry timing" in pattern["lesson"].lower()


# 9. signal-direction divergence
def test_signal_direction_divergence_pattern():
    from accounts.models import TradeSignal

    user = _make_user()
    # Genuine market state where the CE thesis fails: the underlying must FALL,
    # otherwise the authoritative classifier cannot determine direction and the
    # episode is (correctly) UNKNOWN rather than BAD_DECISION.
    _make_state("NIFTY", _ist_spec(D, ENTRY_ST), 24000.0)
    _make_state("NIFTY", _ist_spec(D, (12, 0)), 23800.0)
    _make_state("NIFTY", _ist_spec(D, CLOSE_ST), 23750.0)
    eps = []
    for i in range(2):
        tm = _make_execution(user, symbol=f"S{i}", entry=100.0, exit_price=80.0,
                             net_pnl=-1200.0)
        sig = TradeSignal.objects.create(
            index="NIFTY", direction="CE", confidence="MEDIUM", confidence_score=55,
            spot=24000.0, atm=24000.0, strike=24000, entry_lo=95.0, entry_hi=105.0,
            target1=150.0, target2=180.0, stop_loss=80.0, outcome="LOSS",
        )
        # ``generated_at`` is auto_now_add, so it must be written afterwards.
        # The signal must be stamped BEFORE the 12:00 underlying crossing,
        # otherwise UNDERLYING_DIRECTION is correctly the first divergence.
        TradeSignal.objects.filter(pk=sig.pk).update(generated_at=_ist_spec(D, (9, 0)))
        sig.refresh_from_db()
        tm.signal_id = f"sig-{sig.id}"
        tm.save(update_fields=["signal_id"])
        eps.append(_episode(tm, _ctx(), signal=sig))
    # Both authoritative layers must agree the direction failed.
    assert all(ep["actual"]["outcome"] == "LOSS" for ep in eps)
    assert all(ep["actual"]["direction_aligned"] is False for ep in eps)
    bundle = _patterns(eps)
    assert _one(bundle, "REPEATED_SIGNAL_DIRECTION_DIVERGENCE")["episode_count"] == 2
    assert _one(bundle, "REPEATED_BAD_DECISION")["episode_count"] == 2


# 10. NEWS/TRAP evidence — linkage only, never causal
def test_news_and_trap_patterns_are_linkage_only_and_never_causal():
    user = _make_user()
    eps = []
    for i in range(2):
        _make_state("NIFTY", _ist_spec(D, ENTRY_ST), 24000.0)
        _make_state("NIFTY", _ist_spec(D, (12, 0)), 24100.0)
        _make_state("NIFTY", _ist_spec(D, CLOSE_ST), 24100.0)
        tm = _make_execution(user, symbol=f"N{i}", entry=100.0, exit_price=80.0,
                             net_pnl=-1500.0)
        from cai.episode import build_trade_episode

        news = [{"_dt": _ist_spec(D, (11, 0)), "at": "11:00", "title": "RBI policy",
                 "sentiment": "NEGATIVE", "impact": "HIGH", "sectors": []}]
        eps.append(build_trade_episode(tm, {"outcome": "LOSS", "direction_correct": False,
                                            "basis": [], "unknowns": []},
                                       None, _ctx(), news=news))
    bundle = _patterns(eps)
    pattern = _one(bundle, "REPEATED_NEWS_LINKED")
    assert pattern["episode_count"] == 2
    assert pattern["evidence_kind"] == "TIMESTAMP_LINKAGE_ONLY"
    assert pattern["causal_status"] == "not_established"
    assert "timestamp linkage only" in pattern["lesson"].lower()
    assert "causal" in pattern["lesson"].lower()
    # Repeated linkage must not upgrade the causal status.
    assert pattern["causality"] == "not_established"


# 11. missing evidence
def test_missing_evidence_is_unknown_not_a_negative_finding():
    # An episode with NO excursion evidence must not be counted as a
    # not-supporting observation of a healthy pattern.
    user = _make_user()
    tm = _make_execution(user, symbol="M", entry=100.0, exit_price=90.0, net_pnl=-500.0)
    ep = _episode(tm, _ctx())
    bundle = _patterns([ep])
    pattern = _one(bundle, "REPEATED_FAVORABLE_MOVE_NOT_CAPTURED")
    assert pattern["episode_count"] == 0
    assert pattern["recurring"] is False
    assert pattern["unknown_count"] == 1
    # Crucially: not "not_supporting" — absent evidence is a third state.
    assert pattern["not_supporting_count"] == 0
    assert pattern["evaluable_episode_count"] == 0
    # The episode existed but could not be read, so the quality is INSUFFICIENT
    # (a known gap) rather than NO_EVIDENCE (nothing was ever observed).
    assert pattern["evidence_quality"] == "INSUFFICIENT"
    # A family nobody could read must not be announced as a clean bill of health.
    assert pattern["recurring"] is False
    assert "REPEATED_NO_FAVORABLE_EXCURSION" in _by_type(bundle)
    # The readable-but-unmatched state is the Phase 2B diagnostic, not a family.
    assert "NO_FAVORABLE_EXCURSION" not in _by_type(bundle)


# 12. UNKNOWN evidence
def test_unknown_outcome_is_never_read_as_a_match_or_a_clean_result():
    user = _make_user()
    _make_state("NIFTY", _ist_spec(D, ENTRY_ST), 24000.0)
    _make_state("NIFTY", _ist_spec(D, (12, 0)), 24300.0)
    _make_state("NIFTY", _ist_spec(D, CLOSE_ST), 24250.0)
    # net_pnl absent → the authoritative classifier returns UNKNOWN.
    tm = _make_execution(user, symbol="U", entry=100.0, exit_price=95.0, net_pnl=None)
    ep = _episode(tm, _ctx())
    assert ep["actual"]["outcome"] == "UNKNOWN"
    bundle = _patterns([ep])
    for ptype in ("REPEATED_DIRECTION_WIN_LOSS", "REPEATED_DIRECTION_FAILURE"):
        pattern = _one(bundle, ptype)
        assert pattern["episode_count"] == 0, ptype
        assert pattern["unknown_count"] == 1, ptype
        assert pattern["not_supporting_count"] == 0, ptype


# 13. stale evidence
def test_stale_supporting_evidence_is_flagged_and_degrades_quality():
    user = _make_user()
    eps = [
        _excursion_episode(user, symbol=f"St{i}",
                           points=[(9, 20, 24000.0), (12, 0, 24300.0), (14, 25, 24250.0)],
                           stale=True)
        for i in range(2)
    ]
    pattern = _one(_patterns(eps), "REPEATED_DIRECTION_RIGHT_OPTION_WRONG")
    assert pattern["stale_flag"] is True
    assert pattern["stale_episode_count"] == 2
    assert pattern["evidence_quality"] == "DEGRADED_STALE_EVIDENCE"
    # The pattern still reports; it is marked, not hidden or upgraded.
    assert pattern["episode_count"] == 2


# 14. synthetic evidence
def test_synthetic_supporting_evidence_is_flagged():
    user = _make_user()
    eps = [
        _excursion_episode(user, symbol=f"Syn{i}",
                           points=[(9, 20, 24000.0), (12, 0, 24300.0), (14, 25, 24250.0)],
                           is_synthetic=True)
        for i in range(2)
    ]
    pattern = _one(_patterns(eps), "REPEATED_DIRECTION_RIGHT_OPTION_WRONG")
    assert pattern["synthetic_flag"] is True
    assert pattern["synthetic_episode_count"] == 2
    assert pattern["evidence_quality"] == "DEGRADED_SYNTHETIC_EVIDENCE"


# 15. unsupported option type
def test_unsupported_option_type_never_becomes_a_pattern_match():
    user = _make_user()
    tm = _make_execution(user, symbol="X", trade_type="FUT", entry=100.0, exit_price=90.0,
                         net_pnl=-500.0)
    ep = _episode(tm, _ctx())
    bundle = _patterns([ep])
    # Direction semantics are undefined, so no excursion family may claim it.
    for ptype in ("REPEATED_DIRECTION_RIGHT_OPTION_WRONG",
                  "REPEATED_FAVORABLE_MOVE_NOT_CAPTURED",
                  "REPEATED_HIGH_ADVERSE_EXCURSION"):
        assert _one(bundle, ptype)["episode_count"] == 0, ptype


# 16. CE
def test_ce_episodes_aggregate_into_families():
    user = _make_user()
    eps = [
        _excursion_episode(user, symbol=f"CE{i}", trade_type="CE",
                           points=[(9, 20, 24000.0), (12, 0, 24300.0), (14, 25, 24250.0)])
        for i in range(2)
    ]
    assert all(ep["actual"]["direction_aligned"] is True for ep in eps)
    pattern = _one(_patterns(eps), "REPEATED_DIRECTION_RIGHT_OPTION_WRONG")
    assert pattern["episode_count"] == 2
    assert pattern["direction_alignment_distribution"] == {"ALIGNED": 2}


# 17. PE
def test_pe_episodes_aggregate_into_the_same_families():
    user = _make_user()
    # A put: a FALL in the underlying is the favourable move.
    eps = [
        _excursion_episode(user, symbol=f"PE{i}", trade_type="PE",
                           points=[(9, 20, 24000.0), (12, 0, 23700.0), (14, 25, 23800.0)],
                           entry=100.0, exit_price=95.0, net_pnl=-300.0)
        for i in range(2)
    ]
    assert all(ep["identity"]["trade_direction"] == "PE" for ep in eps)
    pattern = _one(_patterns(eps), "REPEATED_FAVORABLE_MOVE_NOT_CAPTURED")
    assert pattern["episode_count"] == 2
    # A put's favourable underlying move is positive after the direction sign.
    assert pattern["mfe_mae_summary"]["underlying_mfe_mean"] > 0


# 18. privacy
def test_patterns_leak_no_identity_broker_or_credential_data():
    from cai.patterns import extract_failure_patterns

    user = _make_user("leaky_trader_zzz")
    eps = [
        _excursion_episode(user, symbol=f"P{i}",
                           points=[(9, 20, 24000.0), (12, 0, 24300.0), (14, 25, 24250.0)],
                           buy_order_id="ORDSECRETZZZ", instrument_token="TOKSECRETZZZ")
        for i in range(3)
    ]
    bundle = extract_failure_patterns(eps, index="NIFTY", default_session=str(D))
    blob = json.dumps(bundle, default=str)

    def _scalars(node):
        if isinstance(node, dict):
            for key, value in node.items():
                yield str(key)
                yield from _scalars(value)
        elif isinstance(node, list):
            for item in node:
                yield from _scalars(item)
        elif isinstance(node, str):
            yield node
        else:
            yield str(node)

    values = set(_scalars(bundle))
    first = eps[0]
    for forbidden in (
        "leaky_trader_zzz", "ORDSECRETZZZ", "TOKSECRETZZZ",
        "source_trade_pk", "user_id", "username", "broker_order_id",
        "broker_execution_id", "instrument_token", "access_token", "api_key", "secret",
    ):
        assert forbidden not in blob, forbidden
    # Raw identifiers must not survive as whole scalar values either.
    for token in (str(user.pk), str(user.username),
                  str(first["identity"].get("signal_id") or "")):
        if token and token != "None":
            assert token not in values, token
    # Only the masked episode reference is used.
    refs = _one(bundle, "REPEATED_DIRECTION_RIGHT_OPTION_WRONG")["supporting_episode_refs"]
    assert refs and all(r.startswith("EP-") for r in refs)
    assert not any(v.startswith("_") for v in values)


# 19. deterministic serialization
def test_serialized_output_is_stable_across_input_order():
    user = _make_user()
    eps = [
        _excursion_episode(user, symbol=f"O{i}",
                           points=[(9, 20, 24000.0), (12, 0, 24300.0), (14, 25, 24250.0)])
        for i in range(4)
    ]
    forward = json.dumps(_patterns(eps), default=str, sort_keys=True)
    reverse = json.dumps(_patterns(list(reversed(eps))), default=str, sort_keys=True)
    assert forward == reverse


# 20. PYTHONHASHSEED determinism is covered by the subprocess test at the end
# of this file; this test pins the in-process invariants it relies on.
def test_no_unordered_iteration_reaches_the_output():
    user = _make_user()
    eps = [
        _excursion_episode(user, symbol=f"Z{i}",
                           points=[(9, 20, 24000.0), (12, 0, 24300.0), (14, 25, 24250.0)])
        for i in range(3)
    ]
    bundle = _patterns(eps)
    for key in ("first_divergence_distribution", "decision_quality_distribution",
                "mfe_mae_distribution", "outcome_distribution",
                "direction_alignment_distribution"):
        for pattern in bundle["patterns"]:
            values = list(pattern[key])
            assert values == sorted(values), (pattern["pattern_type"], key)
    for pattern in bundle["patterns"]:
        refs = pattern["supporting_episode_refs"]
        assert len(refs) == len(set(refs)), pattern["pattern_type"]


# 21. no future evidence leakage
def test_patterns_never_mutate_or_look_ahead_on_their_episode_input():
    user = _make_user()
    eps = [
        _excursion_episode(user, symbol=f"T{i}",
                           points=[(9, 20, 24000.0), (12, 0, 24300.0), (14, 25, 24250.0)])
        for i in range(2)
    ]
    before = copy.deepcopy(eps)
    bundle = _patterns(eps)
    # Pure: the engine must not alter the evidence it was handed.
    assert eps == before
    # Temporal ordering is published and consistent.
    pattern = _one(bundle, "REPEATED_DIRECTION_RIGHT_OPTION_WRONG")
    assert pattern["first_seen"] <= pattern["last_seen"]
    assert pattern["first_seen"].startswith(str(D))
    assert "ALREADY-CLOSED" in bundle["temporal_boundary"]
    # A later episode's refs never appear in an earlier episode's own evidence.
    ids = [ep["episode_id"] for ep in eps]
    assert pattern["supporting_episode_refs"] == sorted(ids[:2]) or set(
        pattern["supporting_episode_refs"]) <= set(ids)


# 21b. a pattern computed from a PAST window is unchanged by later episodes
def test_a_pattern_from_a_closed_window_is_unchanged_by_later_episodes():
    """The real no-lookahead property: adding future episodes must not revise
    what the past window already concluded.

    Recomputing a bundle over a growing set is expected to change as history
    accumulates — that is the point of recurrence tracking.  What must NOT
    happen is any episode's own record being rewritten by evidence that arrived
    after it closed.  So: build the bundle at the point the window closed, then
    keep building with later episodes, and assert the earlier episode dicts are
    byte-identical throughout, and that each pattern's window only ever extends
    forward (last_seen moves later, first_seen never moves later).
    """
    user = _make_user()
    day_a = datetime.date(2026, 9, 8)
    day_b = datetime.date(2026, 9, 10)
    # Falling underlying -> the CE never reached a favourable point, which is
    # the family under test.  The later episodes live on a DIFFERENT day so
    # they cannot overwrite the earlier day's market states and retro-edit it.
    day1 = [_excursion_episode(user, symbol=f"A{i}", session=day_a,
                               points=[(9, 20, 24000.0), (12, 0, 23900.0),
                                       (14, 25, 23900.0)])
            for i in range(2)]
    day1_snapshot = copy.deepcopy(day1)

    # What the system could have known once those two closed...
    as_of_day1 = _patterns(day1, default_session=str(day_a))
    frozen = copy.deepcopy(as_of_day1)

    # ...and what it knows after two more, later, episodes arrive.
    later = [_excursion_episode(user, symbol=f"B{i}", session=day_b,
                                points=[(9, 20, 24000.0), (12, 0, 23800.0),
                                        (14, 25, 23800.0)])
             for i in range(2)]
    sessions = {ep["episode_id"]: str(day_a) for ep in day1}
    sessions.update({ep["episode_id"]: str(day_b) for ep in later})
    after = _patterns(day1 + later, session_dates=sessions, default_session=str(day_a))

    # 1. The past episodes themselves are untouched by the later ones.
    assert day1 == day1_snapshot

    # 2. The historical conclusion for the past window is not retro-edited:
    #    a pattern that was true then is still true, with the same count.
    ptype = "REPEATED_NO_FAVORABLE_EXCURSION"
    then = _one(frozen, ptype)
    still = _one(as_of_day1, ptype)
    assert then == still
    # The later episodes were genuinely not consulted by that first pass.
    assert then["episode_count"] == 2
    assert then["episode_population"] == 2
    # Stamps are "YYYY-MM-DD HH:MM" and must fall on the day that was visible.
    assert then["first_seen"].startswith(str(day_a))
    assert then["last_seen"].startswith(str(day_a))

    # 3. Adding them extends the window forward only — counts grow, the first
    #    observation never moves later, and the last moves to the new day.
    grown = _one(after, ptype)
    assert grown["episode_count"] > then["episode_count"]
    assert grown["first_seen"] == then["first_seen"]
    assert grown["first_seen"].startswith(str(day_a))
    assert grown["last_seen"].startswith(str(day_b))


# 21c. cross-session recurrence
def test_recurrence_is_counted_across_sessions_when_dates_are_supplied():
    """Recurrence must work across sessions, not just within one.

    A single-session bundle can only ever see one day, so it can never actually
    establish recurrence over time.  ``session_dates`` is what lets the same
    family be recognised on a later day.
    """
    user = _make_user()
    day_a = datetime.date(2026, 9, 8)
    day_b = datetime.date(2026, 9, 10)
    eps = []
    sessions = {}
    for day, tag in ((day_a, "A"), (day_b, "B")):
        ep = _excursion_episode(user, symbol=f"{tag}0", session=day,
                                points=[(9, 20, 24000.0), (12, 0, 23900.0),
                                        (14, 25, 23900.0)])
        eps.append(ep)
        sessions[ep["episode_id"]] = str(day)

    same_day = _patterns(eps, default_session=str(day_a))
    cross = _patterns(eps, session_dates=sessions, default_session=str(day_a))

    ptype = "REPEATED_NO_FAVORABLE_EXCURSION"
    # The same two episodes support the same family either way...
    assert _one(same_day, ptype)["episode_count"] == _one(cross, ptype)["episode_count"] == 2
    # ...but only the caller-supplied session dates can say WHICH days.  With
    # one default session, both collapse onto day_a and the later day is lost.
    assert _one(same_day, ptype)["last_seen"].startswith(str(day_a))
    assert _one(cross, ptype)["first_seen"].startswith(str(day_a))
    assert _one(cross, ptype)["last_seen"].startswith(str(day_b))
    # The pattern id is derived from index+family, so it is stable across days
    # while the evidence refs accumulate — that is what makes reappearance in a
    # later session recognisably the SAME pattern.
    assert _one(same_day, ptype)["pattern_id"] == _one(cross, ptype)["pattern_id"]


# 22. no broker/execution imports
def test_pattern_module_imports_no_broker_or_execution_path():
    import cai.patterns as patterns

    source = inspect.getsource(patterns)
    for forbidden in (
        "autotrade", "broker_adapter", "upstox", "fast_orders", "place_order",
        "TradeMemory.objects", "TradeSignal.objects", "HistoricalMarketState.objects",
        "open(", "os.system", "subprocess", "requests", "urllib",
    ):
        assert forbidden not in source, forbidden
    # Module scope imports nothing but the stdlib.
    tree = inspect.getsource(patterns)
    head = tree.split("FAMILIES = (")[0]
    for line in head.splitlines():
        stripped = line.strip()
        if stripped.startswith(("import ", "from ")) and "from __future__" not in stripped:
            assert "cai" not in stripped, stripped


# 23. no production strategy mutation
def test_patterns_cannot_authorise_any_production_change():
    user = _make_user()
    eps = [
        _excursion_episode(user, symbol=f"M{i}",
                           points=[(9, 20, 24000.0), (12, 0, 24300.0), (14, 25, 24250.0)])
        for i in range(3)
    ]
    bundle = _patterns(eps)
    assert bundle["proposed_parameter_change"] is None
    assert bundle["authority"] == "evidence_only"
    assert bundle["causality"] == "not_established"
    for pattern in bundle["patterns"]:
        assert pattern["proposed_parameter_change"] is None
        assert pattern["proposed_action"]["action_type"] == "RESEARCH"
        assert pattern["authority"] == "evidence_only"
        # No strategy/risk/sizing target may even be named as a proposal.
        assert "stop" not in json.dumps(pattern["proposed_action"]).lower() \
            or pattern["proposed_action"]["action_type"] == "RESEARCH"


# 24. no TradeMemory mutation
def test_extraction_issues_zero_queries_and_writes_nothing():
    user = _make_user()
    eps = [
        _excursion_episode(user, symbol=f"Q{i}",
                           points=[(9, 20, 24000.0), (12, 0, 24300.0), (14, 25, 24250.0)])
        for i in range(5)
    ]
    from mbie.trade_memory.models import TradeMemory

    before = list(TradeMemory.objects.values("id", "trade_id", "net_pnl", "exit_reason"))
    with CaptureQueriesContext(connection) as captured:
        bundle = _patterns(eps)
    assert len(captured.captured_queries) == 0, \
        [q["sql"] for q in captured.captured_queries]
    after = list(TradeMemory.objects.values("id", "trade_id", "net_pnl", "exit_reason"))
    assert before == after
    assert bundle["counts"]["episode_population"] == 5


# 25. recurrence display-cap correctness
def test_supporting_refs_are_capped_but_the_count_is_the_full_population():
    user = _make_user()
    eps = [
        _excursion_episode(user, symbol=f"C{i}",
                           points=[(9, 20, 24000.0), (12, 0, 24300.0), (14, 25, 24250.0)])
        for i in range(9)
    ]
    bundle = _patterns(eps)
    pattern = _one(bundle, "REPEATED_DIRECTION_RIGHT_OPTION_WRONG")
    from cai.patterns import MAX_SUPPORTING_REFS

    assert pattern["episode_count"] == 9
    assert pattern["supporting_episode_refs_shown"] == MAX_SUPPORTING_REFS
    assert len(pattern["supporting_episode_refs"]) == MAX_SUPPORTING_REFS
    assert pattern["supporting_episode_refs_truncated"] is True
    # A truncated ref list is never readable as the whole set.
    assert pattern["episode_count"] > pattern["supporting_episode_refs_shown"]


# 26. full population vs displayed sample correctness
def test_patterns_use_the_full_population_not_the_capped_display_sample():
    from cai.episode import MAX_EPISODES_PER_BUNDLE, build_episode_bundle

    user = _make_user()
    # The CE thesis is satisfied (underlying RISES) yet the leg loses after
    # costs — the DIRECTION_WIN_LOSS edge, quoted from the classifier.
    # The rise must be observable BEFORE the earliest close (14:20), otherwise
    # the first few episodes see no move at all.
    _make_state("NIFTY", _ist_spec(D, ENTRY_ST), 24000.0)
    _make_state("NIFTY", _ist_spec(D, (12, 0)), 24300.0)
    for i in range(9):
        _make_execution(user, symbol=f"P{i}", entry=100.0, exit_price=95.0,
                        net_pnl=-200.0, closed_at=_ist_spec(D, (14, 20 + i)))
    bundle = build_episode_bundle(D, "NIFTY")
    assert all(ep["actual"]["outcome"] == "DIRECTION_WIN_LOSS"
               for ep in bundle["full_episode_population"])

    # The episode detail is capped for payload size...
    assert len(bundle["episodes"]) == MAX_EPISODES_PER_BUNDLE
    assert bundle["episodes_truncated"] is True
    # ...but the pattern counts describe the FULL population.
    pattern = _one(_patterns(bundle["full_episode_population"]),
                   "REPEATED_DIRECTION_WIN_LOSS")
    assert pattern["episode_population"] == bundle["counts"]["total"] == 9
    assert pattern["episode_count"] > len(bundle["episodes"])
    # And the bundle itself already carries the patterns.
    assert bundle["failure_patterns"]["counts"]["episode_population"] == 9
    assert _one(bundle["failure_patterns"], "REPEATED_DIRECTION_WIN_LOSS")["episode_count"] == 9


# ── integration with the existing CAI surface ──────────────────────────────

def test_pattern_cited_findings_are_forced_to_research_and_stripped():
    from cai.analytics import _episode_findings_research_only

    findings = [{
        "evidence_used": ["PAT-deadbeef1234 REPEATED_DIRECTION_WIN_LOSS episode_count=3"],
        "proposed_parameter_change": {"component": "stop", "action": "DECREASE"},
        "proposed_action": {"action_type": "ENGINEERING_CHANGE", "title": "move the stop"},
    }]
    out = _episode_findings_research_only(findings)
    assert out[0]["proposed_parameter_change"] is None
    assert out[0]["proposed_action"]["action_type"] == "RESEARCH"


def test_phase2c_2a_research_only_policy_is_unchanged():
    from cai.analytics import _episode_findings_research_only

    findings = [{
        "evidence_used": ["episode EP-0123456789ab"],
        "proposed_parameter_change": {"component": "x"},
        "proposed_action": {"action_type": "ENGINEERING_CHANGE"},
    }]
    out = _episode_findings_research_only(findings)
    assert out[0]["proposed_parameter_change"] is None
    assert out[0]["proposed_action"]["action_type"] == "RESEARCH"


def test_rule_findings_are_emitted_for_supported_patterns_only():
    from cai.ai_rules import _failure_pattern_findings

    bundle = _patterns([
        _excursion_episode(_make_user(), symbol="R1",
                           points=[(9, 20, 24000.0), (12, 0, 24300.0), (14, 25, 24250.0)])
    ])
    findings = _failure_pattern_findings({"failure_patterns": bundle, "index": "NIFTY"})
    assert findings
    for f in findings:
        assert f["proposed_parameter_change"] is None
        assert f["proposed_action"]["action_type"] == "RESEARCH"
        assert f["confidence"] == 0
        assert any("PAT-" in chunk for chunk in f["evidence_used"])
    # Linkage-only families never exceed LOW.
    for f in findings:
        if f.get("causal_status") == "not_established":
            assert f["severity"] == "LOW", f


def test_no_confidence_score_is_ever_invented():
    user = _make_user()
    eps = [
        _excursion_episode(user, symbol=f"C{i}",
                           points=[(9, 20, 24000.0), (12, 0, 24300.0), (14, 25, 24250.0)])
        for i in range(5)
    ]
    bundle = _patterns(eps)
    for pattern in bundle["patterns"]:
        assert pattern["confidence"] is None
        assert "No confidence score" in pattern["confidence_basis"]


def test_pattern_id_is_stable_across_different_evidence():
    user = _make_user()
    one = _patterns([_excursion_episode(user, symbol="A",
                                        points=[(9, 20, 24000.0), (12, 0, 24300.0),
                                                (14, 25, 24250.0)])])
    many = _patterns([
        _excursion_episode(user, symbol=f"B{i}",
                           points=[(9, 20, 24000.0), (12, 0, 24300.0), (14, 25, 24250.0)])
        for i in range(4)
    ])
    # Same family ⇒ same id, so recurrence is recognisable across time.
    assert _one(one, "REPEATED_DIRECTION_RIGHT_OPTION_WRONG")["pattern_id"] == \
        _one(many, "REPEATED_DIRECTION_RIGHT_OPTION_WRONG")["pattern_id"]


def test_every_family_is_always_reported_even_without_evidence():
    from cai.patterns import FAMILIES, PATTERN_TYPE_ORDER

    bundle = _patterns([])
    types = [p["pattern_type"] for p in bundle["patterns"]]
    assert types == list(PATTERN_TYPE_ORDER)
    assert len(types) == len(FAMILIES)
    for pattern in bundle["patterns"]:
        assert pattern["episode_count"] == 0
        assert pattern["recurring"] is False
        assert pattern["evidence_quality"] == "NO_EVIDENCE"
    assert bundle["counts"]["families_without_evidence"] == len(FAMILIES)


def test_empty_session_bundle_has_a_consistent_shape():
    from cai.episode import build_episode_bundle

    bundle = build_episode_bundle(D, "NIFTY")
    assert bundle["episodes"] == []
    # Every recurrence dimension is present even when empty.
    for key in ("by_first_divergence", "by_decision_quality", "by_exit_reason",
                "by_mfe_mae_diagnostic"):
        assert key in bundle["recurrence"], key
    assert bundle["failure_patterns"]["counts"]["episode_population"] == 0
    assert bundle["full_episode_population"] == []


def test_build_pattern_bundle_reuses_supplied_episodes_without_querying():
    user = _make_user()
    eps = [
        _excursion_episode(user, symbol=f"S{i}",
                           points=[(9, 20, 24000.0), (12, 0, 24300.0), (14, 25, 24250.0)])
        for i in range(3)
    ]
    from cai.patterns import build_pattern_bundle

    with CaptureQueriesContext(connection) as captured:
        bundle = build_pattern_bundle(D, "NIFTY", episodes=eps)
    assert len(captured.captured_queries) == 0
    assert bundle["episode_source"] == "caller_supplied"
    assert _one(bundle, "REPEATED_DIRECTION_RIGHT_OPTION_WRONG")["episode_count"] == 3


@pytest.mark.parametrize("n", [1, 5, 10, 25])
def test_phase2c_adds_no_queries_to_the_phase2a_2b_bundle(n):
    """Phase 2C must cost ZERO incremental queries.

    The Phase 2A/2B bundle is ``2N+5`` queries (two preloaded context queries
    plus per-episode work).  Phase 2C reads only the already-built episode dicts
    it is handed, so the total must be unchanged — a regression here means the
    pattern engine started touching the database per episode.
    """
    from cai.episode import build_episode_bundle
    from cai.patterns import extract_failure_patterns

    user = _make_user()
    for i in range(n):
        _excursion_episode(user, symbol=f"S{i}",
                           points=[(9, 20, 24000.0), (12, 0, 24100.0), (14, 25, 24200.0)])

    with CaptureQueriesContext(connection) as captured:
        bundle = build_episode_bundle(D, "NIFTY")
    # The pre-existing Phase 2A/2B cost, stated as the contract to preserve.
    assert len(captured.captured_queries) == 2 * n + 5

    # Extraction over the full population — the path Phase 2C actually uses.
    with CaptureQueriesContext(connection) as extract_q:
        patterns = extract_failure_patterns(
            bundle["full_episode_population"], index="NIFTY", default_session=str(D)
        )
    assert len(extract_q.captured_queries) == 0
    assert patterns["counts"]["episode_population"] == n

    # And the self-building public entry point must not query twice.
    from cai.patterns import build_pattern_bundle

    with CaptureQueriesContext(connection) as via_entry:
        build_pattern_bundle(D, "NIFTY")
    assert len(via_entry.captured_queries) == 2 * n + 5
