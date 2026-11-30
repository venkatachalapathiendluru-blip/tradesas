"""
SL / Target / Quote-Guard Scenario Tests.

Exercises the REAL decision engine (_check_trade / _ltp_from_cache /
_get_live_quote path) under different market scenarios, including exact
replays of the 2026-09-15 forensic audit trades (NIFTY 23300 PE 0DTE):

  - trades 285/289/294/295/296: genuine SL triggers on a whipsawing
    expiry-day contract (stop-then-reversal)
  - "false-SL" near-miss guard: quote ABOVE the stop must NOT close
  - fresh-vs-stale-vs-synthetic quote provenance guards in _ltp_from_cache
  - T1 partial booking, T2 full close, trailing-SL close, time-stop + NRML
    exemption, and the monitor's OPEN-only filter (closed positions can
    never be re-exited by a post-stop reversal)

No broker APIs are touched (all paper). Tests are read-only w.r.t. the
production DB (Django test DB, transaction-rolled-back).
"""
import datetime
from decimal import Decimal
from unittest.mock import patch

import pytest


# ── helpers ───────────────────────────────────────────────────────────────────


def _make_trade(user, *, index="NIFTY", strike=23300, option_type="PE",
                entry="129.15", sl="116.24", target="142.07", t1=None,
                product_type="MIS", created_now=True, profile=None):
    from autotrade.models import AutoTrade

    trade = AutoTrade.objects.create(
        user=user,
        index=index,
        strike=strike,
        option_type=option_type,
        lots=1,
        lot_size=65,
        quantity=65,
        entry_price=Decimal(entry),
        sl_price=Decimal(sl),
        target_price=Decimal(target),
        t1_price=Decimal(t1) if t1 else None,
        paper_trade=True,
        product_type=product_type,
        status="OPEN",
        signal_ref="WAR_ROOM_AUTO:TREND:939",
        notes="Manual paper trade via one-click execute",
    )
    if not created_now:
        AutoTrade.objects.filter(pk=trade.pk).update(
            created_at=datetime.datetime.now(datetime.timezone.utc)
            - datetime.timedelta(minutes=50)
        )
        trade.refresh_from_db()
    return trade


@pytest.fixture
def user_and_profile():
    from django.contrib.auth.models import User
    from autotrade.models import AutoTradeProfile

    user = User.objects.create_user("scen_sl_user", password="testpass")
    profile, _ = AutoTradeProfile.objects.get_or_create(user=user)
    profile.paper_mode = True
    profile.enabled = False
    profile.virtual_balance = Decimal("100000.00")
    profile.save()
    return user, profile


def _run_check(trade, ltp):
    """Run _check_trade with a controlled LTP; refresh the trade row."""
    from autotrade import tasks

    with patch.object(tasks, "_ltp_and_quote", return_value=(ltp, {})):
        tasks._check_trade(trade)
    trade.refresh_from_db()


@pytest.mark.django_db
class TestSlScenario:
    """The decision engine under realistic market scenarios (paper)."""

    def test_sl_hit_below_stop_closes_and_refunds(self, user_and_profile):
        """LTP below SL → SL exit at the sampled LTP, loss booked, capital refunded."""
        user, profile = user_and_profile
        trade = _make_trade(user, entry="125.60", sl="113.04", target="138.16")
        vbal_before = float(profile.virtual_balance)
        _run_check(trade, ltp=104.35)
        assert trade.status == "CLOSED"
        assert trade.exit_reason == "SL"
        assert float(trade.exit_price) == 104.35
        expected_pnl = (104.35 - 125.60) * 65  # -1381.25
        assert abs(float(trade.pnl) - expected_pnl) < 0.01
        # paper refund = entry cost + pnl (entry debit already sat on balance)
        assert abs(float(profile.virtual_balance)
                   - (vbal_before + 125.60 * 65 + expected_pnl)) < 0.01

    def test_sl_hit_exact_equal_level(self, user_and_profile):
        """LTP exactly equal to the SL level still triggers (rule is `<=`)."""
        user, _ = user_and_profile
        trade = _make_trade(user, entry="110.10", sl="99.09", target="121.11")
        _run_check(trade, ltp=99.09)
        assert trade.status == "CLOSED"
        assert trade.exit_reason == "SL"
        assert float(trade.exit_price) == 99.09

    def test_no_sl_when_quote_above_stop(self, user_and_profile):
        """A genuine quote ABOVE the SL must NOT close (no false SL)."""
        user, _ = user_and_profile
        trade = _make_trade(user, entry="129.15", sl="116.24", target="142.07")
        _run_check(trade, ltp=117.65)  # 2026-09-15 tape print at 15:18 (audit near-miss)
        assert trade.status == "OPEN"
        assert trade.exit_price is None

    def test_target_hit_closes_with_profit(self, user_and_profile, monkeypatch):
        """LTP >= target → TARGET exit at that LTP, profit booked, refunded.
        (Exit v2 off: with it on, paper rides past T2 — see the runner tests.)"""
        monkeypatch.setattr("autotrade.services.trailing_sl.exit_v2_active", lambda t: False)
        user, profile = user_and_profile
        trade = _make_trade(user, entry="105.25", sl="94.73", target="130.00")
        vbal_before = float(profile.virtual_balance)
        _run_check(trade, ltp=132.00)
        assert trade.status == "CLOSED"
        assert trade.exit_reason == "TARGET"
        assert float(trade.exit_price) == 132.00
        expected_pnl = (132.00 - 105.25) * 65
        assert abs(float(profile.virtual_balance)
                   - (vbal_before + 105.25 * 65 + expected_pnl)) < 0.01

    def test_monitor_never_rechecks_closed_trades(self, user_and_profile, monkeypatch):
        """Post-stop reversal can't re-exit: monitor processes OPEN trades only."""
        from autotrade import tasks
        from autotrade.models import AutoTrade

        user, _ = user_and_profile
        open_t = _make_trade(user, entry="124.00", sl="111.60", target="136.40")
        closed_t = _make_trade(user, entry="124.00", sl="111.60", target="136.40")
        closed_t.status = "CLOSED"
        closed_t.exit_reason = "SL"
        closed_t.save()

        seen = []
        monkeypatch.setattr(tasks, "_is_market_hours", lambda: True)

        def _rec(trade):
            seen.append(trade.pk)

        with patch.object(tasks, "_check_trade", side_effect=_rec):
            tasks.monitor_positions()

        assert seen == [open_t.pk]  # closed trade never re-checked
        closed_t.refresh_from_db()
        assert closed_t.exit_reason == "SL"  # unchanged by an "open" poll

    def test_t1_partial_books_half_and_trails_to_cost(self, user_and_profile):
        """LTP >= T1 → 50% booked, half P&L locked, SL trails to cost+5%."""
        user, _ = user_and_profile
        trade = _make_trade(user, entry="100.00", sl="90.00", target="150.00", t1="120.00")
        _run_check(trade, ltp=125.00)  # above T1, below T2
        assert trade.status == "OPEN"
        assert trade.half_exited is True
        # Exit v2 (paper): trail starts at T1, 12% below HWM 125 = 110 (> cost+5%)
        assert float(trade.trailing_sl_price) == 110.00
        assert abs(float(trade.pnl) - (125.00 - 100.00) * 32) < 0.01  # floor(65/2)

    def test_t1_then_target_full_close_uses_remaining_qty(self, user_and_profile, monkeypatch):
        """After T1 booking, a T2 hit closes with only the remaining qty."""
        from autotrade import tasks

        monkeypatch.setattr(tasks, "_mtf_tape", lambda index: None)  # no trend → plain T2 exit
        # exit v2 off (a live trade without EXIT_V2_LIVE): paper always rides past T2
        monkeypatch.setattr("autotrade.services.trailing_sl.exit_v2_active", lambda t: False)
        user, profile = user_and_profile
        trade = _make_trade(user, entry="100.00", sl="90.00", target="150.00", t1="120.00")
        _run_check(trade, ltp=125.00)  # T1 books 32
        _run_check(trade, ltp=160.00)  # T2 hit on remaining 33
        assert trade.status == "CLOSED"
        assert trade.exit_reason == "TARGET"
        assert float(trade.exit_price) == 160.00
        expected = (125.00 - 100.00) * 32 + (160.00 - 100.00) * 33
        assert abs(float(trade.pnl) - expected) < 0.01

    def test_t1_then_trailing_sl_closes_second_half(self, user_and_profile):
        """After T1, a trailing-SL breach closes the risk-free second half."""
        user, _ = user_and_profile
        trade = _make_trade(user, entry="100.00", sl="90.00", target="150.00", t1="120.00")
        _run_check(trade, ltp=125.00)  # T1 books 32, trail → 105
        _run_check(trade, ltp=104.50)  # below trail 105.00 → TRAIL_SL on remaining 33
        assert trade.status == "CLOSED"
        assert trade.exit_reason == "TRAIL_SL"
        expected = (125.00 - 100.00) * 32 + (104.50 - 100.00) * 33
        assert abs(float(trade.pnl) - expected) < 0.01

    def test_t2_runner_rides_when_trend_aligned(self, user_and_profile, monkeypatch):
        """Trend-aligned runner past T2 stays OPEN; trail locks max(T1, HWM-15%)."""
        from autotrade import tasks

        monkeypatch.setattr(tasks, "_mtf_tape", lambda index: "BEARISH")
        user, _ = user_and_profile
        trade = _make_trade(user, entry="100.00", sl="90.00", target="130.00", t1="115.00")
        _run_check(trade, ltp=118.00)  # T1 books 32, trail → 105
        _run_check(trade, ltp=132.00)  # past T2 → runner; v2 trail 12% below 132 = 116.16 (> T1 lock 115)
        assert trade.status == "OPEN"
        assert float(trade.trailing_sl_price) == 116.16
        _run_check(trade, ltp=200.00)  # new high → v2 trail 12% below 200 = 176 (runner's own 15% = 170)
        assert trade.status == "OPEN"
        assert float(trade.trailing_sl_price) == 176.00
        assert float(trade.trail_high_water) == 200.00
        _run_check(trade, ltp=169.00)  # breach → TRAIL_SL on remaining 33
        assert trade.status == "CLOSED"
        assert trade.exit_reason == "TRAIL_SL"
        expected = (118.00 - 100.00) * 32 + (169.00 - 100.00) * 33
        assert abs(float(trade.pnl) - expected) < 0.01

    def test_t2_runner_falls_back_to_t1_lock(self, user_and_profile, monkeypatch):
        """Runner that reverses straight after T2 exits at the T1 lock, not cost."""
        from autotrade import tasks

        monkeypatch.setattr(tasks, "_mtf_tape", lambda index: "BEARISH")
        user, _ = user_and_profile
        trade = _make_trade(user, entry="100.00", sl="90.00", target="130.00", t1="115.00")
        _run_check(trade, ltp=118.00)
        _run_check(trade, ltp=131.00)
        _run_check(trade, ltp=114.00)  # below T1 lock 115
        assert trade.status == "CLOSED"
        assert trade.exit_reason == "TRAIL_SL"

    def test_t2_runner_not_used_against_trend(self, user_and_profile, monkeypatch):
        """Tape against the position → classic full TARGET exit at T2."""
        from autotrade import tasks

        monkeypatch.setattr(tasks, "_mtf_tape", lambda index: "BULLISH")  # PE position
        monkeypatch.setattr("autotrade.services.trailing_sl.exit_v2_active", lambda t: False)
        user, _ = user_and_profile
        trade = _make_trade(user, entry="100.00", sl="90.00", target="130.00", t1="115.00")
        _run_check(trade, ltp=118.00)
        _run_check(trade, ltp=132.00)
        assert trade.status == "CLOSED"
        assert trade.exit_reason == "TARGET"

    def test_paper_runner_rides_past_t2_even_against_the_tape(self, user_and_profile, monkeypatch):
        """Exit v2 (paper): reaching T2 is the trend — the runner rides on its
        trail instead of closing (21 Oct 2026: SENSEX 74000PE closed at T2
        ₹399 while the fall ran 3 more hours)."""
        from autotrade import tasks

        monkeypatch.setattr(tasks, "_mtf_tape", lambda index: "BULLISH")  # PE position, tape disagrees
        user, _ = user_and_profile
        trade = _make_trade(user, entry="100.00", sl="90.00", target="130.00", t1="115.00")
        _run_check(trade, ltp=118.00)
        _run_check(trade, ltp=132.00)
        assert trade.status == "OPEN" and float(trade.trailing_sl_price) >= 115.00   # never below T1
        _run_check(trade, ltp=250.00)
        _run_check(trade, ltp=215.00)                                           # 12 % below 250 = 220
        assert trade.status == "CLOSED" and trade.exit_reason == "TRAIL_SL"
        assert abs(float(trade.pnl) - ((118.00 - 100.00) * 32 + (215.00 - 100.00) * 33)) < 0.01

    def test_trail_runs_after_t1_tick(self, user_and_profile, monkeypatch):
        """Continuous trail updates on ticks after the T1 tick (was dead code)."""
        from autotrade import tasks

        monkeypatch.setattr(tasks, "_mtf_tape", lambda index: None)
        user, _ = user_and_profile
        trade = _make_trade(user, entry="100.00", sl="90.00", target="200.00", t1="120.00")
        _run_check(trade, ltp=125.00)  # T1, trail → 105
        _run_check(trade, ltp=180.00)  # v2: 12% below HWM 180 = 158.4 (v1 was 20% → 144)
        assert trade.status == "OPEN"
        assert float(trade.trailing_sl_price) == 158.40

    def test_time_stop_exits_stagnant_mis_position(self, user_and_profile, monkeypatch):
        """>45-min position, no move, above SL, below +3% → TIMESTOP (MIS only)."""
        from marketdata import scalp_engine
        from autotrade import tasks

        user, profile = user_and_profile
        trade = _make_trade(user, entry="100.00", sl="75.00", target="150.00",
                            created_now=False)
        monkeypatch.setattr(scalp_engine, "_trend_from_mtf", lambda _i: "NEUTRAL")
        # ensure no cached mtf tape short-circuits (Django test cache is empty)
        monkeypatch.setattr(
            "django.core.cache.cache.get", lambda _k, default=None: None, raising=False
        )
        _run_check(trade, ltp=98.00)
        assert trade.status == "CLOSED"
        assert trade.exit_reason == "TIMESTOP"
        assert float(trade.exit_price) == 98.00
        assert float(trade.pnl) < 0  # below entry

    def test_time_stop_skips_nrml_overnight(self, user_and_profile, monkeypatch):
        """NRML overnight holds are exempt from the intraday time-stop."""
        from marketdata import scalp_engine

        user, _ = user_and_profile
        trade = _make_trade(user, entry="100.00", sl="75.00", target="150.00",
                            product_type="NRML", created_now=False)
        monkeypatch.setattr(scalp_engine, "_trend_from_mtf", lambda _i: "BEARISH")
        _run_check(trade, ltp=98.00)
        assert trade.status == "OPEN"  # NRML exemption

    def test_audit_replay_294_sl(self, user_and_profile):
        """Replay: trade 294 (SL 113.04) crossed by tape print 112.00 → SL."""
        user, _ = user_and_profile
        trade = _make_trade(user, entry="125.60", sl="113.04", target="138.16")
        _run_check(trade, ltp=112.00)
        assert trade.status == "CLOSED"
        assert trade.exit_reason == "SL"
        assert float(trade.exit_price) == 112.00

    def test_audit_replay_295_sl(self, user_and_profile):
        """Replay: trade 295 (SL 111.60) deep-breached by 15:20 purge 72.80."""
        user, _ = user_and_profile
        trade = _make_trade(user, entry="124.00", sl="111.60", target="136.40")
        _run_check(trade, ltp=84.05)
        assert trade.status == "CLOSED"
        assert trade.exit_reason == "SL"
        assert float(trade.exit_price) == 84.05

    def test_audit_replay_296_sl(self, user_and_profile):
        """Replay: trade 296 (SL 116.24) crossed by liveprice tick 115.75 → SL."""
        user, _ = user_and_profile
        trade = _make_trade(user, entry="129.15", sl="116.24", target="142.07")
        _run_check(trade, ltp=115.75)
        assert trade.status == "CLOSED"
        assert trade.exit_reason == "SL"
        assert float(trade.exit_price) == 115.75

    def test_audit_replay_285_289_sl_at_96_30(self, user_and_profile):
        """Replay: 285/289 stops (99.09 / 96.34) crossed by the 14:43 print 96.30."""
        user, _ = user_and_profile
        for entry, sl in (("110.10", "99.09"), ("107.05", "96.34")):
            trade = _make_trade(user, entry=entry, sl=sl, target="121.11")
            _run_check(trade, ltp=96.30)
            assert trade.status == "CLOSED"
            assert trade.exit_reason == "SL"
            assert float(trade.exit_price) == 96.30


@pytest.mark.django_db
class TestQuoteProvenanceGuards:
    """_ltp_from_cache must only ever return a genuine, fresh, non-synthetic quote."""

    def _patched_env(self, monkeypatch, dc_get=None, dc_age=None,
                     live_decision=None, instrument_key="NSE_FO|46341"):
        import autotrade.services.instrument_lookup as il
        import autotrade.services.quote_gate as qg
        import optionchain.data_cache as dc
        from autotrade.services.quote_gate import QuoteDecision

        monkeypatch.setattr(il, "get_instrument_key",
                            lambda *a, **k: (instrument_key, 65))
        monkeypatch.setattr(qg, "get_live_quote", lambda *a, **k: (
            live_decision if live_decision is not None
            else QuoteDecision(False, "live quote unavailable")
        ))
        monkeypatch.setattr(dc, "get", lambda *a, **k: dc_get)
        monkeypatch.setattr(dc, "get_age", lambda *a, **k: dc_age)
        from autotrade import tasks
        return tasks._ltp_from_cache

    def test_fresh_genuine_liveprice_is_used(self, monkeypatch):
        from autotrade.services.quote_gate import QuoteDecision
        fn = self._patched_env(
            monkeypatch,
            live_decision=QuoteDecision(True, ltp=104.35, source="upstox"),
        )
        assert fn("NIFTY", 23300, "PE") == 104.35

    def test_stale_liveprice_falls_back_to_fresh_data_cache(self, monkeypatch):
        from autotrade.services.quote_gate import QuoteDecision
        fn = self._patched_env(
            monkeypatch,
            live_decision=QuoteDecision(False, "live quote is stale"),
            dc_get={"chain": {23300: {"pe": 112.0}}, "source": "upstox"},
            dc_age=5.0,
        )
        assert fn("NIFTY", 23300, "PE") == 112.0

    def test_synthetic_data_cache_rejected_returns_none(self, monkeypatch):
        fn = self._patched_env(
            monkeypatch,
            dc_get={"chain": {23300: {"pe": 999.0}}, "source": "synthetic"},
            dc_age=5.0,
        )
        assert fn("NIFTY", 23300, "PE") is None

    def test_stale_data_cache_rejected_returns_none(self, monkeypatch):
        fn = self._patched_env(
            monkeypatch,
            dc_get={"chain": {23300: {"pe": 112.0}}, "source": "upstox"},
            dc_age=181.0,  # > 180s guard
        )
        assert fn("NIFTY", 23300, "PE") is None

    def test_empty_cache_returns_none_not_fabricated(self, monkeypatch):
        fn = self._patched_env(monkeypatch, dc_get=None, dc_age=5.0)
        assert fn("NIFTY", 23300, "PE") is None

    def test_instrument_resolution_failure_still_uses_guarded_fallback(self, monkeypatch):
        fn = self._patched_env(
            monkeypatch,
            instrument_key=None,
            dc_get={"chain": {23300: {"pe": 112.0}}, "source": "upstox"},
            dc_age=5.0,
        )
        assert fn("NIFTY", 23300, "PE") == 112.0