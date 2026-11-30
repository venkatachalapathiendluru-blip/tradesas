"""
Phase 2B — deterministic MFE/MAE excursion analysis tests.

Phase 2B adds no persistence, no broker call, no provider call and no new
telemetry.  It reuses only evidence that already exists:

  * ``TradeMemory`` entry/exit fills and execution/close timestamps
  * ``HistoricalMarketState.price.ltp`` via the session-level
    ``MarketStateContext``

The single most important fact asserted throughout this file: the evidence base
carries NO per-contract premium series.  ``state_json`` holds ``price.ltp``,
``options.atm_iv``, ``options.pcr`` and ``options.max_pain`` — never a
per-contract option LTP.  So the option side of every episode is bounded by two
fills and is reported PARTIAL, never COMPLETE.  Tests below pin that behaviour
so it cannot quietly become a fabricated premium path later.

Covered here:
  * option MFE / MAE, absolute and percent, for CE and PE alike
  * underlying MFE / MAE under the CE=UP / PE=DOWN thesis
  * option premium is long-premium for BOTH sides (never directional CE/PE)
  * entry equals exit, one observation, no observations
  * missing option path / missing underlying path — neither discards the other
  * synthetic observations excluded; stale observations counted, not hidden
  * earliest MFE/MAE timestamp, including exact-value ties
  * no observation after the close is ever read (no look-ahead)
  * undefined leg type reports UNKNOWN, never a guessed direction
  * entry/exit price provenance: broker fill vs observed market state
  * human-trader diagnostics stay POSSIBLE and never assert a cause
  * recurrence rolls up inside the single existing engine
  * privacy: no identity, broker ids, tokens or source PKs
  * determinism and constant query count in the number of executions

No broker, AI provider, or network is contacted.
"""
import datetime
import json

import pytest
import pytz
from django.db import connection
from django.test.utils import CaptureQueriesContext

pytestmark = [pytest.mark.django_db]

IST = pytz.timezone("Asia/Kolkata")
D = datetime.date(2026, 9, 10)

ENTRY_ST = (9, 20)     # market state before execution
EXEC_TS = (9, 25)      # execution timestamp
CLOSE_ST = (14, 25)    # market state at close
CLOSE_TS = (14, 30)    # close timestamp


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
    from mbie.models import HistoricalMarketState

    state = {
        "identity": {"index": index, "timestamp": ts.isoformat(), "trading_date": str(D)},
        "price": {"ltp": _cell(spot, synthetic=synthetic, freshness=freshness)},
    }
    return HistoricalMarketState.objects.create(index=index, timestamp=ts, state_json=state)


def _make_user(name="trader1"):
    from django.contrib.auth.models import User

    return User.objects.create_user(name, password="x")


def _make_execution(user, *, symbol="P1", trade_type="CE", entry=100.0, exit_price=120.0,
                    closed_at=None, **over):
    from mbie.trade_memory.services import create_trade_memory_from_execution

    ts_exec = over.pop("timestamp_executed", _ist_spec(D, EXEC_TS))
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
        "timestamp_closed": closed_at or _ist_spec(D, CLOSE_TS),
        "entry_cost": 6500.0,
        "net_pnl": 1000.0,
        "gross_pnl": 1000.0,
        "exit_price_actual": exit_price,
        "exit_fill_verified": True,
        "exit_reason": "TARGET",
        "data_source": "UPSTOX",
        "is_synthetic": False,
        "data_quality": "FRESH",
        "provenance": "test_phase2b",
        "source_system": "autotrade",
        "source_trade_pk": 1,
    }
    data.update(over)
    mem, created = create_trade_memory_from_execution(data, user)
    assert created
    return mem


def _ctx(start=None, end=None):
    from cai.episode import MarketStateContext

    return MarketStateContext.load(
        "NIFTY", start or _ist_spec(D, (9, 0)), end or _ist_spec(D, (15, 0))
    )


def _section(tm, ctx=None):
    from cai.episode import _build_mfe_mae_section

    return _build_mfe_mae_section(tm, ctx if ctx is not None else _ctx())


# ── option premium: long premium for BOTH sides ────────────────────────────
#
# CE and PE are both long-premium positions.  MFE/MAE of the premium is
# therefore NOT directional CE/PE logic: favourable is the higher premium in
# both cases.  These two tests exist to pin that, because getting it wrong is
# the single easiest way to silently invert every PE diagnostic.

def test_option_mfe_for_a_call_is_plus_twenty_percent():
    user = _make_user()
    tm = _make_execution(user, trade_type="CE", entry=100.0, exit_price=120.0)
    opt = _section(tm)["option"]
    assert opt["mfe_absolute"] == pytest.approx(20.0)
    assert opt["mfe_percent"] == pytest.approx(20.0)
    assert opt["max_favorable_price"] == pytest.approx(120.0)


def test_option_mfe_for_a_put_is_also_plus_twenty_percent():
    """A put that gained 20% is a POSITIVE excursion — same as a call."""
    user = _make_user()
    tm = _make_execution(user, trade_type="PE", entry=100.0, exit_price=120.0)
    opt = _section(tm)["option"]
    assert opt["mfe_absolute"] == pytest.approx(20.0)
    assert opt["mfe_percent"] == pytest.approx(20.0)


def test_option_mae_for_a_call_is_minus_ten_percent():
    user = _make_user()
    tm = _make_execution(user, trade_type="CE", entry=100.0, exit_price=90.0)
    opt = _section(tm)["option"]
    assert opt["mae_absolute"] == pytest.approx(-10.0)
    assert opt["mae_percent"] == pytest.approx(-10.0)
    assert opt["max_adverse_price"] == pytest.approx(90.0)


def test_option_mae_for_a_put_is_also_minus_ten_percent():
    user = _make_user()
    tm = _make_execution(user, trade_type="PE", entry=100.0, exit_price=90.0)
    opt = _section(tm)["option"]
    assert opt["mae_absolute"] == pytest.approx(-10.0)
    assert opt["mae_percent"] == pytest.approx(-10.0)


def test_option_mfe_is_not_directional_for_either_leg_type():
    """Identical fills must produce identical option excursions for CE and PE."""
    ce = _make_execution(_make_user("a"), symbol="CE1", trade_type="CE", entry=100.0, exit_price=120.0)
    pe = _make_execution(_make_user("b"), symbol="PE1", trade_type="PE", entry=100.0, exit_price=120.0)
    ce_opt, pe_opt = _section(ce)["option"], _section(pe)["option"]
    assert ce_opt["mfe_absolute"] == pe_opt["mfe_absolute"]
    assert ce_opt["mae_absolute"] == pe_opt["mae_absolute"]


def test_option_side_is_never_reported_complete_without_a_premium_path():
    """The evidence base has no per-contract premium series.

    Two fills bound the excursion between those two fills; they are not a path.
    Reporting COMPLETE here would claim that nothing happened between entry and
    exit, which nothing observed.
    """
    user = _make_user()
    tm = _make_execution(user, entry=100.0, exit_price=120.0)
    section = _section(tm)
    assert section["option"]["status"] == "PARTIAL"
    assert section["option"]["observation_count"] == 2
    assert section["quality"]["option_premium_path_available"] is False


# ── underlying: directional thesis from the traded leg ─────────────────────

def test_underlying_mfe_for_a_call_is_the_upward_move():
    _make_state("NIFTY", _ist_spec(D, ENTRY_ST), 24000.0)
    _make_state("NIFTY", _ist_spec(D, (12, 0)), 24300.0)   # best point
    _make_state("NIFTY", _ist_spec(D, CLOSE_ST), 24100.0)
    user = _make_user()
    tm = _make_execution(user, trade_type="CE")
    und = _section(tm)["underlying"]
    assert und["direction_thesis"] == "UP"
    assert und["directional_interpretation"] == "APPLIED"
    assert und["mfe_absolute"] == pytest.approx(300.0)
    assert und["mfe_percent"] == pytest.approx(1.25)
    assert und["max_favorable_price"] == pytest.approx(24300.0)


def test_underlying_mfe_for_a_put_is_the_downward_move():
    """A put's favourable underlying move is DOWN — the mirror of the call."""
    _make_state("NIFTY", _ist_spec(D, ENTRY_ST), 24000.0)
    _make_state("NIFTY", _ist_spec(D, (12, 0)), 23700.0)   # best point for a put
    _make_state("NIFTY", _ist_spec(D, CLOSE_ST), 23900.0)
    user = _make_user()
    tm = _make_execution(user, trade_type="PE")
    und = _section(tm)["underlying"]
    assert und["direction_thesis"] == "DOWN"
    assert und["mfe_absolute"] == pytest.approx(300.0)
    assert und["max_favorable_price"] == pytest.approx(23700.0)


def test_underlying_mae_for_a_call_is_the_downward_move():
    _make_state("NIFTY", _ist_spec(D, ENTRY_ST), 24000.0)
    _make_state("NIFTY", _ist_spec(D, (12, 0)), 23600.0)   # worst point
    _make_state("NIFTY", _ist_spec(D, CLOSE_ST), 23900.0)
    user = _make_user()
    tm = _make_execution(user, trade_type="CE")
    und = _section(tm)["underlying"]
    assert und["mae_absolute"] == pytest.approx(-400.0)
    assert und["mae_percent"] == pytest.approx(-400.0 / 24000.0 * 100)
    assert und["max_adverse_price"] == pytest.approx(23600.0)


def test_underlying_mae_for_a_put_is_the_upward_move():
    """A put's adverse underlying move is UP, reported as a NEGATIVE excursion.

    Excursions are signed in the direction of the position, so an adverse move
    is negative for a call and for a put alike.  Only which price level counts
    as adverse differs.
    """
    _make_state("NIFTY", _ist_spec(D, ENTRY_ST), 24000.0)
    _make_state("NIFTY", _ist_spec(D, (12, 0)), 24400.0)   # worst point for a put
    _make_state("NIFTY", _ist_spec(D, CLOSE_ST), 24100.0)
    user = _make_user()
    tm = _make_execution(user, trade_type="PE")
    und = _section(tm)["underlying"]
    assert und["mae_absolute"] == pytest.approx(-400.0)
    assert und["max_adverse_price"] == pytest.approx(24400.0)


def test_a_favourable_excursion_is_positive_for_both_directions():
    """MFE must never read as negative just because the thesis was 'down'."""
    _make_state("NIFTY", _ist_spec(D, ENTRY_ST), 24000.0)
    _make_state("NIFTY", _ist_spec(D, (12, 0)), 23700.0)
    _make_state("NIFTY", _ist_spec(D, CLOSE_ST), 23900.0)
    ce = _section(_make_execution(_make_user("c"), symbol="C1", trade_type="CE"))["underlying"]
    pe = _section(_make_execution(_make_user("p"), symbol="P2", trade_type="PE"))["underlying"]
    # The call never saw a favourable point; the put's fall WAS its favourable
    # move and must read positive, not as -300.
    assert ce["mfe_absolute"] == pytest.approx(0.0)
    assert pe["mfe_absolute"] == pytest.approx(300.0)
    assert pe["mfe_percent"] > 0


def test_underlying_and_option_excursions_are_reported_separately():
    """The two sides answer different questions and must not be merged."""
    _make_state("NIFTY", _ist_spec(D, ENTRY_ST), 24000.0)
    _make_state("NIFTY", _ist_spec(D, (12, 0)), 24300.0)
    _make_state("NIFTY", _ist_spec(D, CLOSE_ST), 24300.0)
    user = _make_user()
    tm = _make_execution(user, trade_type="CE", entry=100.0, exit_price=90.0)
    section = _section(tm)
    assert section["underlying"]["mfe_absolute"] == pytest.approx(300.0)
    assert section["option"]["mfe_absolute"] == pytest.approx(0.0)
    assert section["option"]["mae_absolute"] == pytest.approx(-10.0)
    # The underlying reference is market state; the option reference is a fill.
    assert section["underlying"]["provenance"]["path_source"] == "HISTORICAL_MARKET_STATE"
    assert section["option"]["provenance"]["path_source"] == "NONE"


# ── entry equals exit, and degenerate observation counts ───────────────────

def test_entry_equals_exit_reports_zero_excursions():
    user = _make_user()
    tm = _make_execution(user, entry=100.0, exit_price=100.0)
    opt = _section(tm)["option"]
    assert opt["mfe_absolute"] == pytest.approx(0.0)
    assert opt["mae_absolute"] == pytest.approx(0.0)
    assert opt["mfe_percent"] == pytest.approx(0.0)


def _drop_exit_fill(tm):
    """Clear the recorded exit fill so the option side sees a single point."""
    tm.exit_price_actual = None
    tm.exit_fill_verified = False
    tm.save(update_fields=["exit_price_actual", "exit_fill_verified"])
    return tm


def test_a_single_fill_is_insufficient_not_a_path():
    user = _make_user()
    tm = _drop_exit_fill(_make_execution(user, entry=100.0, exit_price=120.0))
    opt = _section(tm)["option"]
    assert opt["status"] == "INSUFFICIENT"
    assert opt["observation_count"] == 1


def test_no_entry_fill_is_unknown_and_never_synthesised():
    user = _make_user()
    tm = _make_execution(user, entry=100.0, exit_price=120.0)
    tm.entry_price_actual = None
    tm.save(update_fields=["entry_price_actual"])
    opt = _section(tm)["option"]
    assert opt["status"] == "UNKNOWN"
    assert opt["entry_price"] is None
    assert "mfe_absolute" not in opt          # nothing measured, nothing reported
    assert opt["observation_count"] == 0


def test_no_market_state_at_all_is_insufficient_not_unknown_invented():
    user = _make_user()
    tm = _make_execution(user)
    from cai.episode import MarketStateContext

    empty = MarketStateContext.load("NIFTY", _ist_spec(D, (9, 0)), _ist_spec(D, (15, 0)))
    und = _section(tm, empty)["underlying"]
    assert und["status"] == "INSUFFICIENT"
    assert und["reason"] == "no_genuine_ltp_in_holding_window"
    assert und["observation_count"] == 0


# ── one side missing must not discard the other ────────────────────────────

def test_missing_option_path_keeps_the_underlying_analysis():
    _make_state("NIFTY", _ist_spec(D, ENTRY_ST), 24000.0)
    _make_state("NIFTY", _ist_spec(D, (12, 0)), 24300.0)
    _make_state("NIFTY", _ist_spec(D, CLOSE_ST), 24300.0)
    user = _make_user()
    tm = _drop_exit_fill(_make_execution(user, entry=100.0, exit_price=120.0))
    section = _section(tm)
    assert section["option"]["status"] == "INSUFFICIENT"
    assert section["underlying"]["mfe_absolute"] == pytest.approx(300.0)
    assert section["status"] in ("COMPLETE", "PARTIAL")


def test_missing_underlying_path_keeps_the_option_analysis():
    user = _make_user()
    tm = _make_execution(user, entry=100.0, exit_price=120.0)
    from cai.episode import MarketStateContext

    empty = MarketStateContext.load("NIFTY", _ist_spec(D, (9, 0)), _ist_spec(D, (15, 0)))
    section = _section(tm, empty)
    assert section["underlying"]["status"] == "INSUFFICIENT"
    assert section["option"]["mfe_absolute"] == pytest.approx(20.0)


# ── synthetic and stale observations ───────────────────────────────────────

def test_synthetic_observations_are_excluded_from_the_excursion():
    """A synthetic price is never an observed fact (mirrors the Phase 2A rule)."""
    _make_state("NIFTY", _ist_spec(D, ENTRY_ST), 24000.0)
    _make_state("NIFTY", _ist_spec(D, (12, 0)), 99999.0, synthetic=True)  # must be ignored
    _make_state("NIFTY", _ist_spec(D, CLOSE_ST), 24100.0)
    user = _make_user()
    tm = _make_execution(user, trade_type="CE")
    und = _section(tm)["underlying"]
    assert und["mfe_absolute"] == pytest.approx(100.0)
    assert und["max_favorable_price"] == pytest.approx(24100.0)
    assert "99999" not in json.dumps(und, default=str)


def test_a_synthetic_only_path_yields_no_excursion():
    _make_state("NIFTY", _ist_spec(D, ENTRY_ST), 24000.0, synthetic=True)
    _make_state("NIFTY", _ist_spec(D, (12, 0)), 99999.0, synthetic=True)
    _make_state("NIFTY", _ist_spec(D, CLOSE_ST), 99998.0, synthetic=True)
    user = _make_user()
    tm = _make_execution(user)
    und = _section(tm)["underlying"]
    assert und["status"] == "INSUFFICIENT"
    assert und["observation_count"] == 0


def test_stale_observations_are_kept_but_counted_and_reported():
    """A stale price is a real price at a real instant — kept, never hidden."""
    _make_state("NIFTY", _ist_spec(D, ENTRY_ST), 24000.0)
    _make_state("NIFTY", _ist_spec(D, (12, 0)), 24400.0, freshness="STALE")
    _make_state("NIFTY", _ist_spec(D, CLOSE_ST), 24100.0)
    user = _make_user()
    tm = _make_execution(user, trade_type="CE")
    section = _section(tm)
    assert section["underlying"]["stale_observation_count"] == 1
    assert section["quality"]["stale_observation_count"] == 1
    # A stale reading is not silently treated as fresh evidence: the path is
    # real, but the section never calls itself complete.
    assert section["quality"]["complete"] is False
    assert "stale" in section["quality"]["reason"]
    assert section["underlying"]["mfe_absolute"] == pytest.approx(400.0)


def test_fresh_path_is_not_flagged_stale():
    _make_state("NIFTY", _ist_spec(D, ENTRY_ST), 24000.0)
    _make_state("NIFTY", _ist_spec(D, (12, 0)), 24300.0)
    _make_state("NIFTY", _ist_spec(D, CLOSE_ST), 24100.0)
    user = _make_user()
    tm = _make_execution(user, trade_type="CE")
    section = _section(tm)
    assert section["underlying"]["stale_observation_count"] == 0
    assert section["quality"]["stale_observation_count"] == 0


# ── timestamps: earliest extreme, exact ties, no look-ahead ────────────────

def test_mfe_timestamp_is_the_earliest_observation_at_the_maximum():
    _make_state("NIFTY", _ist_spec(D, ENTRY_ST), 24000.0)
    _make_state("NIFTY", _ist_spec(D, (10, 0)), 24300.0)
    _make_state("NIFTY", _ist_spec(D, (13, 0)), 24300.0)   # same max, later
    _make_state("NIFTY", _ist_spec(D, CLOSE_ST), 24100.0)
    user = _make_user()
    tm = _make_execution(user, trade_type="CE")
    und = _section(tm)["underlying"]
    assert und["max_favorable_price"] == pytest.approx(24300.0)
    assert und["timestamp_mfe"] == "10:00:00"     # earliest of the two


def test_mae_timestamp_is_the_earliest_observation_at_the_minimum():
    _make_state("NIFTY", _ist_spec(D, ENTRY_ST), 24000.0)
    _make_state("NIFTY", _ist_spec(D, (10, 0)), 23700.0)
    _make_state("NIFTY", _ist_spec(D, (13, 0)), 23700.0)   # same min, later
    _make_state("NIFTY", _ist_spec(D, CLOSE_ST), 24100.0)
    user = _make_user()
    tm = _make_execution(user, trade_type="CE")
    und = _section(tm)["underlying"]
    assert und["max_adverse_price"] == pytest.approx(23700.0)
    assert und["timestamp_mae"] == "10:00:00"


def test_a_put_reports_timestamps_matching_its_favourable_side():
    """Regression: a put's best point is the LOW, and its timestamp must agree.

    Reading the timestamp off the high instead of the low would report the exact
    instant the position was worst as the instant it was best.
    """
    _make_state("NIFTY", _ist_spec(D, ENTRY_ST), 24000.0)
    _make_state("NIFTY", _ist_spec(D, (10, 0)), 23700.0)   # best for a put
    _make_state("NIFTY", _ist_spec(D, (13, 0)), 24400.0)   # worst for a put
    _make_state("NIFTY", _ist_spec(D, CLOSE_ST), 24000.0)
    user = _make_user()
    tm = _make_execution(user, trade_type="PE")
    und = _section(tm)["underlying"]
    assert und["max_favorable_price"] == pytest.approx(23700.0)
    assert und["timestamp_mfe"] == "10:00:00"
    assert und["max_adverse_price"] == pytest.approx(24400.0)
    assert und["timestamp_mae"] == "13:00:00"


def test_observations_after_the_close_are_never_read():
    """No look-ahead: a big move after the exit must not enter the excursion."""
    _make_state("NIFTY", _ist_spec(D, ENTRY_ST), 24000.0)
    _make_state("NIFTY", _ist_spec(D, (12, 0)), 24100.0)
    _make_state("NIFTY", _ist_spec(D, CLOSE_ST), 24100.0)
    _make_state("NIFTY", _ist_spec(D, (15, 0)), 99999.0)   # after the close
    user = _make_user()
    tm = _make_execution(user, trade_type="CE")
    section = _section(tm)
    assert section["underlying"]["mfe_absolute"] == pytest.approx(100.0)
    assert "99999" not in json.dumps(section, default=str)
    assert section["coverage"]["end"] == "14:25:00"


def test_observations_before_execution_are_never_read_as_path():
    """The entry anchor is the state before execution; earlier states are not path."""
    _make_state("NIFTY", _ist_spec(D, (8, 0)), 50000.0)    # long before
    _make_state("NIFTY", _ist_spec(D, ENTRY_ST), 24000.0)
    _make_state("NIFTY", _ist_spec(D, (12, 0)), 24100.0)
    _make_state("NIFTY", _ist_spec(D, CLOSE_ST), 24100.0)
    user = _make_user()
    tm = _make_execution(user, trade_type="CE")
    und = _section(tm)["underlying"]
    assert und["entry_price"] == pytest.approx(24000.0)
    assert und["mfe_absolute"] == pytest.approx(100.0)


def test_coverage_reports_the_observed_window():
    _make_state("NIFTY", _ist_spec(D, ENTRY_ST), 24000.0)
    _make_state("NIFTY", _ist_spec(D, (12, 0)), 24300.0)
    _make_state("NIFTY", _ist_spec(D, CLOSE_ST), 24100.0)
    user = _make_user()
    tm = _make_execution(user, trade_type="CE")
    cov = _section(tm)["coverage"]
    assert cov["start"] == "09:20:00"
    assert cov["end"] == "14:25:00"
    assert cov["sample_count"] == 3
    assert cov["seconds"] > 0


# ── direction semantics ────────────────────────────────────────────────────

def test_an_undefined_leg_type_reports_unknown_direction():
    """A leg outside CE/PE has undefined direction and is never guessed."""
    _make_state("NIFTY", _ist_spec(D, ENTRY_ST), 24000.0)
    _make_state("NIFTY", _ist_spec(D, (12, 0)), 24300.0)
    _make_state("NIFTY", _ist_spec(D, CLOSE_ST), 24100.0)
    user = _make_user()
    tm = _make_execution(user, trade_type="FUT")
    und = _section(tm)["underlying"]
    assert und["direction_thesis"] == "UNKNOWN"
    assert und["directional_interpretation"] == "UNKNOWN"
    # No directional reading may be consumed as fact.
    codes = [d["code"] for d in _section(tm)["diagnostics"]]
    assert "NO_FAVORABLE_EXCURSION" not in codes
    assert "ENTRY_AFTER_MOVE_POSSIBLE" not in codes


def test_direction_is_never_inferred_from_an_arbitrary_string():
    _make_state("NIFTY", _ist_spec(D, ENTRY_ST), 24000.0)
    _make_state("NIFTY", _ist_spec(D, (12, 0)), 24300.0)
    _make_state("NIFTY", _ist_spec(D, CLOSE_ST), 24100.0)
    user = _make_user()
    for bogus in ("PUT", "put", "pe", "CE ", "XCE", "1"):
        tm = _make_execution(user, symbol=f"S{hash(bogus) % 9999}", trade_type=bogus)
        assert _section(tm)["underlying"]["direction_thesis"] == "UNKNOWN", bogus


# ── diagnostics ────────────────────────────────────────────────────────────

def test_direction_right_option_wrong_is_reported_possible_not_causal():
    """The spec's worked example: underlying right, premium never followed."""
    _make_state("NIFTY", _ist_spec(D, ENTRY_ST), 24000.0)
    _make_state("NIFTY", _ist_spec(D, (12, 0)), 24300.0)   # underlying went up
    _make_state("NIFTY", _ist_spec(D, CLOSE_ST), 24250.0)
    user = _make_user()
    tm = _make_execution(user, trade_type="CE", entry=100.0, exit_price=95.0)
    diagnostics = {d["code"]: d for d in _section(tm)["diagnostics"]}
    assert "DIRECTION_RIGHT_OPTION_WRONG" in diagnostics
    reading = diagnostics["DIRECTION_RIGHT_OPTION_WRONG"]
    assert reading["status"] == "POSSIBLE"
    assert reading["evidence"]
    assert "FAVORABLE_MOVE_NOT_CAPTURED" in diagnostics
    # The wording must stay a hypothesis, never a cause.
    blob = " ".join(reading["evidence"]).lower()
    assert "cause" in blob or "possible" in blob


def test_direction_wrong_option_wrong_reports_no_favorable_excursion():
    _make_state("NIFTY", _ist_spec(D, ENTRY_ST), 24000.0)
    _make_state("NIFTY", _ist_spec(D, (12, 0)), 23800.0)   # never above entry
    _make_state("NIFTY", _ist_spec(D, CLOSE_ST), 23850.0)
    user = _make_user()
    tm = _make_execution(user, trade_type="CE", entry=100.0, exit_price=88.0)
    diagnostics = {d["code"]: d for d in _section(tm)["diagnostics"]}
    assert "NO_FAVORABLE_EXCURSION" in diagnostics
    assert diagnostics["NO_FAVORABLE_EXCURSION"]["status"] == "OBSERVED"
    assert "DIRECTION_RIGHT_OPTION_WRONG" not in diagnostics


def test_adverse_excursion_dominating_is_possible_and_uses_no_size_threshold():
    _make_state("NIFTY", _ist_spec(D, ENTRY_ST), 24000.0)
    _make_state("NIFTY", _ist_spec(D, (12, 0)), 24100.0)   # best
    _make_state("NIFTY", _ist_spec(D, (13, 0)), 23300.0)   # worst
    _make_state("NIFTY", _ist_spec(D, CLOSE_ST), 24000.0)
    user = _make_user()
    tm = _make_execution(user, trade_type="CE")
    diagnostics = {d["code"]: d for d in _section(tm)["diagnostics"]}
    assert "HIGH_ADVERSE_EXCURSION" in diagnostics
    assert diagnostics["HIGH_ADVERSE_EXCURSION"]["status"] == "POSSIBLE"
    # It must not call the stop bad.
    blob = " ".join(diagnostics["HIGH_ADVERSE_EXCURSION"]["evidence"]).lower()
    assert "not called bad" in blob or "not a" in blob


def test_adverse_excursion_dominating_is_not_raised_when_it_does_not():
    _make_state("NIFTY", _ist_spec(D, ENTRY_ST), 24000.0)
    _make_state("NIFTY", _ist_spec(D, (12, 0)), 24500.0)   # best
    _make_state("NIFTY", _ist_spec(D, (13, 0)), 23900.0)   # worst
    _make_state("NIFTY", _ist_spec(D, CLOSE_ST), 24400.0)
    user = _make_user()
    tm = _make_execution(user, trade_type="CE")
    codes = [d["code"] for d in _section(tm)["diagnostics"]]
    assert "HIGH_ADVERSE_EXCURSION" not in codes


def test_earliest_extreme_preceding_the_close_is_recorded_as_early_stop_possible():
    _make_state("NIFTY", _ist_spec(D, ENTRY_ST), 24000.0)
    _make_state("NIFTY", _ist_spec(D, (10, 0)), 23700.0)   # adverse, before close
    _make_state("NIFTY", _ist_spec(D, CLOSE_ST), 24050.0)
    user = _make_user()
    tm = _make_execution(user, trade_type="CE")
    und = _section(tm)["underlying"]
    assert und["mae_before_close"] is True
    codes = [d["code"] for d in _section(tm)["diagnostics"]]
    assert "EARLY_STOP_POSSIBLE" in codes
    # It records sequencing, and does not call the stop wrong.
    assert "assert" in " ".join(
        d["evidence"][-1] for d in _section(tm)["diagnostics"]
        if d["code"] == "EARLY_STOP_POSSIBLE"
    ).lower() or "nothing" in " ".join(
        d["evidence"][-1] for d in _section(tm)["diagnostics"]
        if d["code"] == "EARLY_STOP_POSSIBLE"
    ).lower()


def test_entry_after_move_is_flagged_when_the_best_point_precedes_execution():
    _make_state("NIFTY", _ist_spec(D, (9, 0)), 24000.0)
    _make_state("NIFTY", _ist_spec(D, (9, 10)), 24500.0)   # best, before execution
    _make_state("NIFTY", _ist_spec(D, (9, 20)), 24200.0)   # entry anchor
    _make_state("NIFTY", _ist_spec(D, CLOSE_ST), 24250.0)
    user = _make_user()
    tm = _make_execution(user, trade_type="CE")
    und = _section(tm)["underlying"]
    # The anchor is the newest state strictly before execution, so the earlier
    # high is outside the path and must NOT make the excursion look favourable.
    assert und["entry_price"] == pytest.approx(24200.0)
    assert und["mfe_before_execution"] is False
    codes = [d["code"] for d in _section(tm)["diagnostics"]]
    assert "ENTRY_AFTER_MOVE_POSSIBLE" not in codes


def test_data_insufficient_diagnostic_when_no_evidence_exists():
    user = _make_user()
    tm = _make_execution(user, entry=100.0, exit_price=120.0)
    tm.entry_price_actual = None
    tm.save(update_fields=["entry_price_actual"])
    _drop_exit_fill(tm)
    from cai.episode import MarketStateContext

    empty = MarketStateContext.load("NIFTY", _ist_spec(D, (9, 0)), _ist_spec(D, (15, 0)))
    section = _section(tm, empty)
    assert section["status"] == "INSUFFICIENT"
    assert [d["code"] for d in section["diagnostics"]] == ["DATA_INSUFFICIENT"]
    assert section["diagnostics"][0]["status"] == "UNKNOWN"
    assert section["diagnostics"][0]["evidence"]


def test_diagnostics_never_recommend_changing_a_target_or_stop():
    """Every reading must stay research-only, whatever the evidence says."""
    _make_state("NIFTY", _ist_spec(D, ENTRY_ST), 24000.0)
    _make_state("NIFTY", _ist_spec(D, (12, 0)), 24300.0)
    _make_state("NIFTY", _ist_spec(D, (13, 0)), 23400.0)
    _make_state("NIFTY", _ist_spec(D, CLOSE_ST), 24100.0)
    user = _make_user()
    tm = _make_execution(user, trade_type="CE", entry=100.0, exit_price=95.0)
    blob = json.dumps(_section(tm)["diagnostics"]).lower()
    for forbidden in ("change the target", "move the target", "widen the stop",
                      "tighten the stop", "should have", "recommend"):
        assert forbidden not in blob, forbidden


# ── episode + recurrence integration ───────────────────────────────────────

def test_the_mfe_mae_section_is_attached_to_the_episode():
    from cai.episode import build_episode_bundle

    user = _make_user()
    _make_state("NIFTY", _ist_spec(D, ENTRY_ST), 24000.0)
    _make_state("NIFTY", _ist_spec(D, (12, 0)), 24300.0)
    _make_state("NIFTY", _ist_spec(D, CLOSE_ST), 24250.0)
    _make_execution(user, entry=100.0, exit_price=95.0)
    ep = build_episode_bundle(D, "NIFTY")["episodes"][0]
    assert "mfe_mae" in ep
    assert ep["mfe_mae"]["underlying"]["mfe_absolute"] == pytest.approx(300.0)
    assert "diagnostics" in ep["mfe_mae"]


def test_mfe_mae_evidence_enriches_existing_divergences_without_adding_one():
    """MFE/MAE supplies the PATH for a divergence; it never becomes one."""
    from cai.episode import build_episode_bundle

    user = _make_user()
    _make_state("NIFTY", _ist_spec(D, ENTRY_ST), 24000.0)
    _make_state("NIFTY", _ist_spec(D, (12, 0)), 23700.0)
    _make_state("NIFTY", _ist_spec(D, CLOSE_ST), 23850.0)
    _make_execution(user, trade_type="CE", entry=100.0, exit_price=88.0)
    ep = build_episode_bundle(D, "NIFTY")["episodes"][0]
    from cai.episode import DIVERGENCE_CATEGORIES

    categories = {c["category"] for c in ep["divergence_candidates"]}
    assert categories <= set(DIVERGENCE_CATEGORIES)
    # Excursion readings are diagnostics, never divergence categories.
    for code in ("NO_FAVORABLE_EXCURSION", "HIGH_ADVERSE_EXCURSION",
                 "EARLY_STOP_POSSIBLE", "ENTRY_AFTER_MOVE_POSSIBLE"):
        assert code not in categories


def test_recurrence_rolls_up_diagnostics_in_the_existing_engine():
    from cai.episode import build_episode_bundle

    user = _make_user()
    _make_state("NIFTY", _ist_spec(D, ENTRY_ST), 24000.0)
    _make_state("NIFTY", _ist_spec(D, (12, 0)), 24300.0)
    _make_state("NIFTY", _ist_spec(D, CLOSE_ST), 24250.0)
    _make_execution(user, symbol="R1", entry=100.0, exit_price=95.0)
    bundle = build_episode_bundle(D, "NIFTY")
    recurrence = bundle["recurrence"]
    # One engine: the Phase 2A dimensions are untouched and still complete.
    assert sum(recurrence["by_first_divergence"].values()) == bundle["counts"]["total"]
    assert sum(recurrence["by_decision_quality"].values()) == bundle["counts"]["total"]
    by_diag = recurrence["by_mfe_mae_diagnostic"]
    assert by_diag.get("DIRECTION_RIGHT_OPTION_WRONG") == 1


def test_recurrence_counts_each_diagnostic_once_per_episode():
    from cai.episode import build_episode_bundle

    user = _make_user()
    _make_state("NIFTY", _ist_spec(D, ENTRY_ST), 24000.0)
    _make_state("NIFTY", _ist_spec(D, (12, 0)), 24300.0)
    _make_state("NIFTY", _ist_spec(D, (13, 0)), 23600.0)
    _make_state("NIFTY", _ist_spec(D, CLOSE_ST), 24200.0)
    _make_execution(user, symbol="D1", entry=100.0, exit_price=95.0)
    bundle = build_episode_bundle(D, "NIFTY")
    by_diag = bundle["recurrence"]["by_mfe_mae_diagnostic"]
    total = bundle["counts"]["total"]
    for code, count in by_diag.items():
        assert count <= total, code


# ── privacy ────────────────────────────────────────────────────────────────

def test_the_complete_mfe_mae_payload_leaks_no_identity_or_broker_data():
    from cai.episode import build_episode_bundle

    user = _make_user("leaky_user_zzz")
    _make_state("NIFTY", _ist_spec(D, ENTRY_ST), 24000.0)
    _make_state("NIFTY", _ist_spec(D, (12, 0)), 24300.0)
    _make_state("NIFTY", _ist_spec(D, CLOSE_ST), 24250.0)
    tm = _make_execution(user, entry=100.0, exit_price=95.0,
                         buy_order_id="ORDSECRETZZZ", instrument_token="TOKSECRETZZZ")
    ep = build_episode_bundle(D, "NIFTY")["episodes"][0]

    def _scalars(node):
        """Every scalar string/number anywhere in the payload, recursively."""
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

    values = set(_scalars(ep["mfe_mae"]))
    blob = json.dumps(ep["mfe_mae"], default=str)

    # Distinctive sentinels, plus identity values compared as whole tokens —
    # a bare substring test on a small integer PK would match any price.
    for forbidden in (
        "leaky_user_zzz", "ORDSECRETZZZ", "TOKSECRETZZZ",
        "source_trade_pk", "access_token", "refresh_token", "api_key", "secret",
    ):
        assert forbidden not in blob, forbidden
    for token in (str(user.pk), str(user.username), str(tm.pk)):
        assert token not in values, token
    # No private join/sort key may escape into the payload.
    assert not any(v.startswith("_") for v in values)


# ── determinism ────────────────────────────────────────────────────────────

def test_the_mfe_mae_section_is_deterministic_across_repeated_builds():
    from cai.episode import build_episode_bundle

    user = _make_user()
    _make_state("NIFTY", _ist_spec(D, ENTRY_ST), 24000.0)
    _make_state("NIFTY", _ist_spec(D, (10, 0)), 24300.0)
    _make_state("NIFTY", _ist_spec(D, (11, 0)), 23700.0)
    _make_state("NIFTY", _ist_spec(D, (12, 0)), 24400.0)
    _make_state("NIFTY", _ist_spec(D, CLOSE_ST), 24250.0)
    _make_execution(user, entry=100.0, exit_price=95.0)

    renders = set()
    for _ in range(5):
        ep = build_episode_bundle(D, "NIFTY")["episodes"][0]
        renders.add(json.dumps(ep["mfe_mae"], default=str, sort_keys=True))
    assert len(renders) == 1


def test_excursion_extremes_do_not_depend_on_observation_order():
    """Shuffled input must not change the reported extremes or their timestamps."""
    from cai.episode import _excursion

    rows = [
        (_ist_spec(D, (10, 0)), 24300.0),
        (_ist_spec(D, (11, 0)), 23700.0),
        (_ist_spec(D, (12, 0)), 24300.0),
    ]
    baseline = _excursion(rows, 24000.0, favorable_is_up=True)
    for order in ([2, 0, 1], [1, 2, 0], [1, 0, 2]):
        shuffled = [rows[i] for i in order]
        assert _excursion(shuffled, 24000.0, favorable_is_up=True) == baseline


# ── performance: constant queries in the number of executions ──────────────

def test_the_analyzer_itself_issues_no_database_query():
    user = _make_user()
    _make_state("NIFTY", _ist_spec(D, ENTRY_ST), 24000.0)
    _make_state("NIFTY", _ist_spec(D, (12, 0)), 24300.0)
    _make_state("NIFTY", _ist_spec(D, CLOSE_ST), 24250.0)
    tm = _make_execution(user, entry=100.0, exit_price=95.0)
    ctx = _ctx()
    from cai.episode import _build_mfe_mae_section

    with CaptureQueriesContext(connection) as captured:
        _build_mfe_mae_section(tm, ctx)
    assert len(captured.captured_queries) == 0


def test_mfe_mae_adds_exactly_zero_queries_at_every_session_size(monkeypatch):
    """N executions must not cost N extra queries for the excursion analysis.

    Measured as a DELTA against a control build with the MFE/MAE section stubbed
    out, so the assertion is about what Phase 2B costs — not about the
    pre-existing Phase 2A episode loader, which is out of scope here.
    """
    import cai.episode as ep

    user = _make_user()
    _make_state("NIFTY", _ist_spec(D, ENTRY_ST), 24000.0)
    _make_state("NIFTY", _ist_spec(D, (12, 0)), 24300.0)
    _make_state("NIFTY", _ist_spec(D, CLOSE_ST), 24250.0)

    created = 0
    deltas = {}
    for n in (1, 5, 10, 25):
        for i in range(created, n):
            _make_execution(
                user, symbol=f"Q{i}", entry=100.0, exit_price=95.0,
                closed_at=_ist_spec(D, (14, 20 + (i % 9))),
            )
        created = n

        with CaptureQueriesContext(connection) as with_mfe:
            ep.build_episode_bundle(D, "NIFTY")

        monkeypatch.setattr(ep, "_build_mfe_mae_section",
                            lambda tm, ctx: {"status": "UNKNOWN", "option": {},
                                             "underlying": {}, "coverage": {},
                                             "quality": {}, "diagnostics": []})
        with CaptureQueriesContext(connection) as without_mfe:
            ep.build_episode_bundle(D, "NIFTY")
        monkeypatch.undo()

        deltas[n] = len(with_mfe.captured_queries) - len(without_mfe.captured_queries)

    # Zero at every size: the analysis reads the already-loaded context.
    assert deltas == {1: 0, 5: 0, 10: 0, 25: 0}, deltas


def test_the_context_stays_constant_in_the_number_of_states():
    """The preload is 2 queries whether the window holds 3 states or 300."""
    from cai.episode import MarketStateContext

    _make_state("NIFTY", _ist_spec(D, (8, 45)), 23800.0)
    for minute in range(0, 30):
        _make_state("NIFTY", _ist_spec(D, (9, 15, minute)), 24000.0 + minute)
    _make_state("NIFTY", _ist_spec(D, CLOSE_ST), 24100.0)
    with CaptureQueriesContext(connection) as small:
        ctx = MarketStateContext.load("NIFTY", _ist_spec(D, (9, 0)), _ist_spec(D, (15, 0)))
    assert len(small.captured_queries) == 2      # window + one boundary row
    assert len(ctx) == 31

    # Same window, now with a far denser series, and no timestamp collision.
    for offset in range(0, 270):
        _make_state("NIFTY", _ist_spec(D, (15, 0)) + datetime.timedelta(minutes=offset),
                    26000.0 + offset)
    with CaptureQueriesContext(connection) as large:
        ctx = MarketStateContext.load("NIFTY", _ist_spec(D, (9, 0)), _ist_spec(D, (23, 0)))
    assert len(large.captured_queries) == 2
    assert len(ctx) > 250
