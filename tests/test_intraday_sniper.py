"""
sniper/intraday — tests for the Intraday Sniper engine.

Golden values are reverse-engineered from the strategy workbook
(`~/Downloads/sni 8.xlsx`, sheet rows R4:T24). Scenario row:

    spot close 23130 · CE 23100 @ 152 · PE 23200 @ 98
    CE intrinsic 30 · PE intrinsic 70
    combined 250 · average 125
    CE base 155 → levels [105, 155, 205]
    PE base 195 → levels [145, 195, 245]
    IV gates: CE 30 > 20 ✓ · PE 70 > 100 ✗

These tests are deterministic and pure — no DB, no broker, no network. The
signal must NEVER be fabricated from missing/synthetic data. v0.2.0 enables the
owner-default trigger (spec.PROVISIONAL_TRIGGER_CONFIG); a disabled config
stays RULE_UNRESOLVED.
"""

import datetime
import logging

import pytest

IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
TRADE_DAY = datetime.date(2026, 9, 24)  # Thursday — scheduled trading day

GOLDEN_SPOT = 23130.0
GOLDEN_CE_STRIKE = 23100
GOLDEN_PE_STRIKE = 23200
GOLDEN_CE_PREM = 152.0
GOLDEN_PE_PREM = 98.0


@pytest.fixture(autouse=True)
def _quiet_logging():
    """Silence logging for THIS module only.

    The previous code called ``logging.disable(logging.CRITICAL)`` at import
    time. That is a process-global switch: once this module was collected, every
    record at every level was suppressed for the REST of the pytest session,
    which silently hid the application's CRITICAL/ERROR safety escalations
    (EOD close failures, naked-SL warnings) from any later assertion. Save and
    restore the level so the blast radius is limited to these tests.
    """
    prev = logging.root.manager.disable
    logging.disable(logging.CRITICAL)
    yield
    logging.disable(prev)

GOLDEN_BARS = [
    {"ts": "2026-09-24T09:15:00+05:30", "open": 23090.0, "high": 23110.0, "low": 23070.0, "close": 23100.0, "volume": 912},
    {"ts": "2026-09-24T09:16:00+05:30", "open": 23100.0, "high": 23120.0, "low": 23095.0, "close": 23110.0, "volume": 1330},
    {"ts": "2026-09-24T09:17:00+05:30", "open": 23110.0, "high": 23125.0, "low": 23105.0, "close": 23115.0, "volume": 1205},
    {"ts": "2026-09-24T09:18:00+05:30", "open": 23115.0, "high": 23115.0, "low": 23090.0, "close": 23120.0, "volume": 983},
    {"ts": "2026-09-24T09:19:00+05:30", "open": 23120.0, "high": 23130.0, "low": 23120.0, "close": GOLDEN_SPOT, "volume": 2391},
]


def as_of(hour=9, minute=21):
    return datetime.datetime(2026, 9, 24, hour, minute, tzinfo=IST)


def golden_cache(chain=None, source="upstox", _age_s=1.2):
    if chain is None:
        chain = {
            GOLDEN_CE_STRIKE: {"ce": GOLDEN_CE_PREM, "pe": None},
            GOLDEN_PE_STRIKE: {"ce": None, "pe": GOLDEN_PE_PREM},
        }
    return {
        "spot": GOLDEN_SPOT,
        "source": source,
        "chain": chain,
        "expiry": "2026-10-01",
        "_age_s": _age_s,
    }


class FakeProvider:
    def __init__(self, bars, cache, *, step=50.0, session="live"):
        self._bars = bars
        self._cache = cache
        self._step = step
        self._session = session

    def market_session(self, trading_day):
        return self._session

    def intraday_candles(self, index):
        return self._bars

    def live_cache(self, index):
        return self._cache

    def index_config(self, index):
        return {"strike_step": float(self._step), "lot_size": 65}


def compute(bars, cache, *, provisional=None, backend=None, at=None,
            session="live", step=50.0, persist=True):
    from sniper.intraday.engine import compute_intraday_sniper
    from sniper.intraday.state_machine import DictBackend

    return compute_intraday_sniper(
        "NIFTY",
        now=at or as_of(),
        provider=FakeProvider(bars, cache, step=step, session=session),
        backend=backend or DictBackend(),
        persist=persist,
        provisional=provisional,
    )


def walk(snapshots, *, provisional=None, bars=GOLDEN_BARS, session="live"):
    """Run compute() N times against ONE shared state backend (like live polls)."""
    from sniper.intraday.state_machine import DictBackend

    backend = DictBackend()
    states = []
    for i, cache in enumerate(snapshots):
        p = compute(bars, cache, provisional=provisional, backend=backend,
                    at=as_of(hour=9, minute=21 + i), session=session)
        states.append(p)
    return states


class TestCalculator:
    def test_golden_values(self):
        from sniper.intraday.calculator import calculate_sniper_levels

        r = calculate_sniper_levels(
            GOLDEN_SPOT, GOLDEN_CE_STRIKE, GOLDEN_PE_STRIKE,
            GOLDEN_CE_PREM, GOLDEN_PE_PREM, strike_step=50.0,
        )
        assert r.ce_intrinsic == 30.0
        assert r.pe_intrinsic == 70.0
        assert r.combined_premium == 250.0
        assert r.average_premium == 125.0
        assert r.ce_base == 155.0
        assert r.pe_base == 195.0
        assert r.ce_levels == [105.0, 155.0, 205.0]
        assert r.pe_levels == [145.0, 195.0, 245.0]
        assert r.ce_iv_ok is True
        assert r.pe_iv_ok is False
        assert r.formula_version == "0.1.0"

    def test_boundary_iv_checks(self):
        from sniper.intraday.calculator import calculate_sniper_levels

        # CE intrinsic = 20 → NOT > 20 → gate fails (workbook: "more that 20")
        r = calculate_sniper_levels(23120, 23100, 23200, 152, 98)
        assert r.ce_intrinsic == 20.0
        assert r.ce_iv_ok is False

        # CE intrinsic = 21 → passes
        r = calculate_sniper_levels(23121, 23100, 23200, 152, 98)
        assert r.ce_iv_ok is True

        # PE intrinsic = 100 → NOT > 100 → gate fails ("more that 100")
        r = calculate_sniper_levels(23100, 23100, 23200, 152, 98)
        assert r.pe_intrinsic == 100.0
        assert r.pe_iv_ok is False

        # PE intrinsic = 101 → passes
        r = calculate_sniper_levels(23100, 23100, 23201, 152, 98)
        assert r.pe_intrinsic == 101.0
        assert r.pe_iv_ok is True

    def test_negative_premium_rejected(self):
        from sniper.intraday.calculator import calculate_sniper_levels

        with pytest.raises(ValueError):
            calculate_sniper_levels(GOLDEN_SPOT, GOLDEN_CE_STRIKE, GOLDEN_PE_STRIKE, -1, GOLDEN_PE_PREM)

    def test_bad_index_config(self):
        from sniper.intraday.calculator import calculate_sniper_levels

        with pytest.raises(ValueError):
            calculate_sniper_levels(GOLDEN_SPOT, GOLDEN_CE_STRIKE, GOLDEN_PE_STRIKE, 100, 98, strike_step=0)


class TestCandle:
    def test_golden_candle(self):
        from sniper.intraday.candle import first_5m_candle

        r = first_5m_candle(GOLDEN_BARS, as_of=as_of(), trading_day=TRADE_DAY)
        assert r["status"] in ("ok", "duplicates_dropped")
        assert r["candle"]["open"] == 23090.0
        assert r["candle"]["high"] == 23130.0
        assert r["candle"]["low"] == 23070.0
        assert r["candle"]["close"] == GOLDEN_SPOT
        assert r["bars_used"] == 5

    def test_not_finalised_before_0920(self):
        from sniper.intraday.candle import first_5m_candle

        r = first_5m_candle(GOLDEN_BARS, as_of=as_of(hour=9, minute=18), trading_day=TRADE_DAY)
        assert r["status"] == "not_finalised"
        assert r["candle"] is None

    def test_no_bars(self):
        from sniper.intraday.candle import first_5m_candle

        r = first_5m_candle([], as_of=as_of(), trading_day=TRADE_DAY)
        assert r["status"] == "no_bars"

    def test_missing_minute_in_window(self):
        from sniper.intraday.candle import first_5m_candle

        bars = [b for b in GOLDEN_BARS if "09:17" not in b["ts"]]
        r = first_5m_candle(bars, as_of=as_of(), trading_day=TRADE_DAY)
        assert r["status"] == "window_incomplete"

    def test_duplicates_dropped(self):
        from sniper.intraday.candle import first_5m_candle

        dup = [dict(GOLDEN_BARS[-1], close=22999)]
        r = first_5m_candle(GOLDEN_BARS + dup, as_of=as_of(), trading_day=TRADE_DAY)
        assert r["status"] == "duplicates_dropped"
        assert r["candle"]["close"] == 22999.0  # last-wins
        assert any("duplicate" in w for w in r["warnings"])

    def test_weekend(self):
        from sniper.intraday.candle import is_trading_day

        sat = datetime.date(2026, 9, 26)
        assert is_trading_day(sat) is False


class TestEngineBaseline:
    """Default behaviour — signal never fabricated, levels always honest."""

    def test_reaches_levels_and_never_signals(self):
        states = walk([golden_cache()] * 3, provisional={"enabled": False})
        final = states[-1]
        assert final["state"] == "LEVELS_CALCULATED"
        assert final["signal"] is None
        assert final["signal_status"] == "RULE_UNRESOLVED"

    def test_golden_numbers_complete(self):
        states = walk([golden_cache(), golden_cache()])
        p = states[-1]
        assert p["levels"]["ce_levels"] == [105.0, 155.0, 205.0]
        assert p["levels"]["pe_levels"] == [145.0, 195.0, 245.0]
        assert p["calculations"]["ce_intrinsic"] == 30.0
        assert p["calculations"]["pe_intrinsic"] == 70.0
        assert p["calculations"]["average_premium"] == 125.0
        assert p["calculations"]["ce_base"] == 155.0
        assert p["calculations"]["pe_base"] == 195.0
        assert p["iv_check"]["ce_ok"] is True
        assert p["iv_check"]["pe_ok"] is False
        assert p["expiry_info"]["dte"] == 7          # Oct 1 − Sep 24
        assert p["documented_underlying_only"] is False

    def test_reference_capture_is_idempotent(self):
        # First poll captures 152/98. A later poll with DIFFERENT LTP must NOT
        # re-lock the reference (levels stay on the captured snapshot).
        first = gold = golden_cache()
        later = golden_cache(
            chain={
                GOLDEN_CE_STRIKE: {"ce": 400.0, "pe": None},
                GOLDEN_PE_STRIKE: {"ce": None, "pe": 300.0},
            }
        )
        states = walk([first, later, later])
        p = states[-1]
        assert p["inputs"]["ce_premium"] == GOLDEN_CE_PREM
        assert p["inputs"]["pe_premium"] == GOLDEN_PE_PREM
        assert p["levels"]["ce_levels"] == [105.0, 155.0, 205.0]

    def test_synthetic_source_refused(self):
        states = walk([golden_cache(source="synthetic")])
        assert states[0]["signal"] is None
        assert states[0]["state"] == "DATA_UNAVAILABLE"
        assert "synthetic" in states[0]["status"]

    def test_stale_quotes_refused(self):
        states = walk([golden_cache(_age_s=999.0)])
        assert states[0]["state"] == "DATA_UNAVAILABLE"
        assert "stale" in states[0]["status"]

    def test_zero_age_is_fresh_not_stale(self):
        # Regression: `_age_s or 999.0` treated a genuine 0.0s freshness (the
        # honest "time-of-capture" age in the replay/historical path) as missing
        # and refused it as 999s stale. A 0.0s-old quote must be accepted.
        states = walk([golden_cache(_age_s=0.0), golden_cache(_age_s=0.0)])
        assert states[0]["state"] == "FIRST_CANDLE_READY"
        assert states[1]["state"] == "LEVELS_CALCULATED"
        assert states[1]["signal"] is None

    def test_missing_age_treated_stale(self):
        # A cache with NO _age_s key must still be refused (missing = unknown).
        cache = {
            "spot": GOLDEN_SPOT,
            "source": "upstox",
            "chain": {
                GOLDEN_CE_STRIKE: {"ce": GOLDEN_CE_PREM, "pe": None},
                GOLDEN_PE_STRIKE: {"ce": None, "pe": GOLDEN_PE_PREM},
            },
            "expiry": "2026-10-01",
        }
        states = walk([cache])
        assert states[0]["state"] == "DATA_UNAVAILABLE"
        assert "stale" in states[0]["status"]

    def test_missing_ltp_at_strikes(self):
        states = walk([golden_cache(chain={})])
        assert states[0]["state"] == "DATA_UNAVAILABLE"
        assert "no live LTP" in states[0]["status"]

    def test_weekend_data_unavailable(self):
        from sniper.intraday.engine import compute_intraday_sniper
        from sniper.intraday.state_machine import DictBackend

        p = compute_intraday_sniper(
            "NIFTY",
            now=datetime.datetime(2026, 9, 26, 9, 21, tzinfo=IST),
            provider=FakeProvider(GOLDEN_BARS, golden_cache(), session="closed"),
            backend=DictBackend(),
            persist=True,
        )
        assert p["state"] == "DATA_UNAVAILABLE"
        assert "no trading session" in p["status"]

    def test_early_poll_not_finalised(self):
        states = walk([golden_cache()], bars=GOLDEN_BARS)
        early = compute(
            GOLDEN_BARS, golden_cache(), at=datetime.datetime(2026, 9, 24, 9, 18, tzinfo=IST)
        )
        # stays WAITING while reference interval has not closed
        assert early["state"] == "WAITING_FOR_FIRST_CANDLE"

    def test_no_bars_unavailable(self):
        states = walk([golden_cache()], bars=[])
        assert states[0]["state"] == "DATA_UNAVAILABLE"

    def test_incomplete_window_unavailable(self):
        bars = [b for b in GOLDEN_BARS if "09:17" not in b["ts"]]
        states = walk([golden_cache()], bars=bars)
        assert states[0]["state"] == "DATA_UNAVAILABLE"

    def test_recovers_when_data_returns_after_unavailable(self):
        """A transient data gap must NOT latch the machine for the whole day.

        Live incident: the War Room card is polled before the 09:20 candle
        finalises (or while the option-chain cache is briefly empty). That set
        DATA_UNAVAILABLE, which was declared terminal, so every later poll
        returned the stale record and the card stayed broken all session even
        though a valid candle, levels and live LTPs were available.
        """
        from sniper.intraday.state_machine import DictBackend

        backend = DictBackend()

        # Poll with no bars at all (the live incident: reference candle feed not
        # yet populated) -> unavailable (must still be reported).
        early = compute([], golden_cache(), backend=backend,
                        at=datetime.datetime(2026, 9, 24, 9, 18, tzinfo=IST))
        assert early["state"] == "DATA_UNAVAILABLE"

        # Candle finalises and the live chain is present -> must recover.
        recovered = compute(GOLDEN_BARS, golden_cache(), backend=backend,
                            at=as_of(hour=9, minute=21))
        assert recovered["state"] in ("FIRST_CANDLE_READY", "LEVELS_CALCULATED")

        # And a further good poll must reach the armed/levels state.
        armed = compute(GOLDEN_BARS, golden_cache(), backend=backend,
                       at=as_of(hour=9, minute=22))
        assert armed["levels"] is not None
        assert armed["levels"]["ce_levels"] == [105.0, 155.0, 205.0]
        assert "unavailable" not in str(armed["status"]).lower()

    def test_does_not_re_arm_after_a_fired_signal(self):
        """Recovery must never resurrect or duplicate a day that already fired."""
        from sniper.intraday.state_machine import DictBackend

        backend = DictBackend()
        focus = golden_cache(
            chain={
                GOLDEN_CE_STRIKE: {"ce": 180.0, "pe": None},   # CE ≥ avg -> no Focus PE
                GOLDEN_PE_STRIKE: {"ce": None, "pe": 100.0},  # PE < avg  -> Focus CE
            }
        )
        snaps = [golden_cache(), golden_cache(), focus, focus]
        for i, cache in enumerate(snaps):
            p = compute(GOLDEN_BARS, cache, provisional={"enabled": True},
                        backend=backend, at=as_of(hour=9, minute=21 + i))
        assert p["state"] == "CE_TRIGGERED"
        assert p["signal"] == "CE"

        # Later polls on the same day must keep the single fired signal.
        for i in range(4, 8):
            after = compute(GOLDEN_BARS, focus, provisional={"enabled": True},
                            backend=backend, at=as_of(hour=9, minute=21 + i))
            assert after["state"] == "CE_TRIGGERED"
            assert after["signal"] == "CE"

    def test_data_unavailable_is_not_terminal(self):
        from sniper.intraday.state_machine import (
            CE_TRIGGERED, DATA_UNAVAILABLE, EXPIRED, INVALIDATED,
            PE_TRIGGERED, TERMINAL_STATES,
        )

        assert DATA_UNAVAILABLE not in TERMINAL_STATES
        # Genuine end-of-day / one-shot states stay terminal.
        for s in (CE_TRIGGERED, PE_TRIGGERED, INVALIDATED, EXPIRED):
            assert s in TERMINAL_STATES

    def test_unresolved_rules_registry_present(self):
        states = walk([golden_cache()])
        ids = {r["id"] for r in states[0]["unresolved_rules"]}
        assert "TRIGGER_OPERATOR" in ids
        assert "EXIT_SL_TARGET" in ids
        assert len(ids) >= 10


class TestEngineProvisional:
    """Provisional trigger path — only reachable when explicitly enabled."""

    def test_pe_focus_triggers_pe_signal(self):
        focus = golden_cache(
            chain={
                GOLDEN_CE_STRIKE: {"ce": 90.0, "pe": None},   # CE 90 < avg 125 → Focus PE
                GOLDEN_PE_STRIKE: {"ce": None, "pe": 150.0},  # PE 150 ≥ avg 125 → no Focus CE
            }
        )
        states = walk([golden_cache(), golden_cache(), focus, focus], provisional={"enabled": True})
        final = states[-1]
        assert final["state"] == "PE_TRIGGERED"
        assert final["signal"] == "PE"
        assert final["signal_status"] == "PROVISIONAL_UNRESOLVED_CONFIRM"
        assert "CE ATM/ITM LTP" in (final["trigger_reason"] or "")
        plan = final["trade_plan"]
        # PE levels [145, 195, 245]; entry 150 → first levels ≥ 175: 195, 245
        assert (plan["entry"], plan["sl"], plan["t1"], plan["t2"]) == (150.0, 145.0, 195.0, 245.0)

    def test_ce_focus_triggers_ce_signal(self):
        focus = golden_cache(
            chain={
                GOLDEN_CE_STRIKE: {"ce": 180.0, "pe": None},  # CE ≥ avg 125 → no Focus PE
                GOLDEN_PE_STRIKE: {"ce": None, "pe": 100.0},  # PE 100 < avg 125 → Focus CE
            }
        )
        states = walk([golden_cache(), golden_cache(), focus, focus], provisional={"enabled": True})
        final = states[-1]
        assert final["state"] == "CE_TRIGGERED"
        assert final["signal"] == "CE"
        assert final["signal_status"] == "PROVISIONAL_UNRESOLVED_CONFIRM"

    def test_both_below_average_waits(self):
        both = golden_cache(
            chain={
                GOLDEN_CE_STRIKE: {"ce": 90.0, "pe": None},   # CE 90 < avg 125
                GOLDEN_PE_STRIKE: {"ce": None, "pe": 100.0},  # PE 100 < avg 125
            }
        )
        states = walk([golden_cache(), golden_cache(), both, both], provisional={"enabled": True})
        assert states[-1]["state"] == "LEVELS_CALCULATED"
        assert states[-1]["signal"] is None
        assert "WAIT" in (states[2]["focus_rules"]["provisional_results"]["trigger_reason"] or "")

    def test_golden_example_fires_ce_with_plan(self):
        # Workbook example: PE 98 < avg 125 → Focus CE, confirmed on the next poll
        states = walk([golden_cache()] * 4)  # default (enabled) config
        final = states[-1]
        assert final["state"] == "CE_TRIGGERED" and final["signal"] == "CE"
        plan = final["trade_plan"]
        # CE levels [105, 155, 205]; entry 152 — base 155 is only +3, so skip it
        assert (plan["entry"], plan["sl"], plan["t1"], plan["t2"]) == (152.0, 105.0, 205.0, 255.0)
        assert plan["rr_t1"] == round(53 / 47, 2)
        assert plan["valid"] and plan["lot_risk"] == round(47 * 65)

    def test_focus_flip_before_confirmation_rearms(self):
        pe_focus = golden_cache(
            chain={
                GOLDEN_CE_STRIKE: {"ce": 90.0, "pe": None},
                GOLDEN_PE_STRIKE: {"ce": None, "pe": 150.0},
            }
        )
        states = walk([golden_cache(), golden_cache(), golden_cache(), pe_focus])
        assert states[2]["state"] == "WATCHING_CE"
        assert states[3]["state"] == "LEVELS_CALCULATED"  # CE never confirmed
        assert states[3]["signal"] is None

    def test_no_signal_after_cutoff(self):
        from sniper.intraday.state_machine import DictBackend

        backend = DictBackend()
        for m in (21, 22):
            compute(GOLDEN_BARS, golden_cache(), backend=backend, at=as_of(minute=m))
        p = compute(GOLDEN_BARS, golden_cache(), backend=backend, at=as_of(hour=14, minute=31))
        assert p["state"] == "EXPIRED" and p["signal"] is None

    def test_disabled_never_signals_even_when_focus_met(self):
        focus = golden_cache(
            chain={
                GOLDEN_CE_STRIKE: {"ce": 90.0, "pe": None},
                GOLDEN_PE_STRIKE: {"ce": None, "pe": 100.0},
            }
        )
        states = walk([golden_cache(), golden_cache(), focus, focus], provisional={"enabled": False})
        assert all(s["signal"] is None for s in states)
        assert states[-1]["signal_status"] == "RULE_UNRESOLVED"

    def test_duplicate_signal_guard_terminal(self):
        focus = golden_cache(
            chain={
                GOLDEN_CE_STRIKE: {"ce": 90.0, "pe": None},
                GOLDEN_PE_STRIKE: {"ce": None, "pe": 150.0},
            }
        )
        # Walk: capture → levels → PE focus → triggered; then anti-focus appears.
        states = walk(
            [golden_cache(), golden_cache(), focus, focus, golden_cache()],
            provisional={"enabled": True},
        )
        assert states[3]["state"] == "PE_TRIGGERED"
        assert states[3]["signal"] == "PE"
        # Terminal — once triggered, the machine holds the same signal.
        assert states[4]["state"] == "PE_TRIGGERED"
        assert states[4]["signal"] == "PE"


class TestReplay:
    def _series(self):
        return [
            {"ts": "2026-09-24T09:21:00+05:30", "spot": GOLDEN_SPOT,
             "chain": {GOLDEN_CE_STRIKE: {"ce": GOLDEN_CE_PREM}, GOLDEN_PE_STRIKE: {"pe": GOLDEN_PE_PREM}}, "age_s": 1.0},
            {"ts": "2026-09-24T10:00:00+05:30", "spot": 23140.0,
             "chain": {GOLDEN_CE_STRIKE: {"ce": 90.0}, GOLDEN_PE_STRIKE: {"pe": 150.0}}, "age_s": 1.0},
            {"ts": "2026-09-24T12:00:00+05:30", "spot": 23150.0,
             "chain": {GOLDEN_CE_STRIKE: {"ce": 88.0}, GOLDEN_PE_STRIKE: {"pe": 160.0}}, "age_s": 1.0},
            {"ts": "2026-09-24T12:30:00+05:30", "spot": 23155.0,
             "chain": {GOLDEN_CE_STRIKE: {"ce": 80.0}, GOLDEN_PE_STRIKE: {"pe": 170.0}}, "age_s": 1.0},
        ]

    def test_replay_deterministic_and_reproduces_levels(self):
        from sniper.intraday.replay import replay

        r1 = replay("NIFTY", GOLDEN_BARS, self._series(), provisional={"enabled": True})
        r2 = replay("NIFTY", GOLDEN_BARS, self._series(), provisional={"enabled": True})
        assert r1 == r2  # deterministic
        assert r1["levels"]["ce_levels"] == [105.0, 155.0, 205.0]
        assert r1["levels"]["pe_levels"] == [145.0, 195.0, 245.0]
        assert r1["reference_candle"]["close"] == GOLDEN_SPOT
        ev = r1["evaluations"]
        assert len(ev) == 4
        assert any(e["state"] == "PE_TRIGGERED" for e in ev)
        # final state holds the provisional PE signal
        assert r1["state"] == "PE_TRIGGERED"
        assert r1["signal"] == "PE"

    def test_replay_requires_input(self):
        from sniper.intraday.replay import replay

        with pytest.raises(ValueError):
            replay("NIFTY", [], [])