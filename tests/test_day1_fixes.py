"""
Regression tests for the 2026-07-10 live-session fixes.

Each test pins a bug that corrupted the first clean accuracy-test day:
  1. daily_pnl double-count on trade close (halted auto-trading mid-day)
  2. Option bots (CE_BUY vault deployments) must execute as option trades
  3. Signal persistence anchors levels to the live premium when the
     engine's premium is stale (>25% from tape)
"""

import pytest
from django.contrib.auth.models import User
from unittest.mock import Mock


@pytest.fixture
def user_with_profile(db):
    user = User.objects.create_user(username="day1fix", password="x")
    from autotrade.models import AutoTradeProfile

    profile, _ = AutoTradeProfile.objects.get_or_create(
        user=user, defaults={"paper_mode": True, "enabled": False}
    )
    profile.virtual_balance = 1_000_000
    profile.daily_pnl = 0
    profile.save()
    return user


@pytest.mark.django_db
class TestDailyPnlSingleCount:
    """_close_trade added pnl manually AND via record_trade_result → 2x.
    A real -28.4k day read -56.7k and tripped the loss limit half a day early."""

    def test_close_trade_counts_pnl_exactly_once(self, user_with_profile):
        from autotrade.models import AutoTrade, AutoTradeProfile
        from autotrade.tasks import _close_trade

        trade = AutoTrade.objects.create(
            user=user_with_profile,
            index="NIFTY", strike=24200, option_type="CE",
            instrument_token="", lots=1, lot_size=65, quantity=65,
            entry_price=100.0, sl_price=75.0, target_price=135.0,
            status="OPEN", paper_trade=True, signal_ref="TEST",
        )
        _close_trade(trade, 110.0, "TARGET")

        profile = AutoTradeProfile.objects.get(user=user_with_profile)
        expected = (110.0 - 100.0) * 65  # 650, not 1300
        assert float(profile.daily_pnl) == pytest.approx(expected), (
            f"daily_pnl {profile.daily_pnl} != {expected} — "
            "pnl must be counted exactly once per close"
        )

    def test_record_trade_result_owns_the_update(self, user_with_profile):
        from autotrade.models import AutoTradeProfile

        profile = AutoTradeProfile.objects.get(user=user_with_profile)
        profile.record_trade_result(-500.0)
        profile.refresh_from_db()
        assert float(profile.daily_pnl) == pytest.approx(-500.0)
        assert profile.consecutive_losses == 1


@pytest.mark.django_db
class TestOptionBotExecution:
    @pytest.fixture(autouse=True)
    def market_time(self, monkeypatch):
        import datetime as dt

        import pytz
        from strategy import futures_runner as fr

        monkeypatch.setattr(
            fr.timezone,
            "now",
            lambda: pytz.timezone("Asia/Kolkata").localize(
                dt.datetime(2026, 9, 25, 9, 30)
            ),
        )
        monkeypatch.setattr(
            "autotrade.services.quote_gate.claim_daily_contract",
            lambda *args, **kwargs: True,
        )

    @staticmethod
    def _plugin(signal):
        return type(
            "P",
            (),
            {
                "generate_signal": staticmethod(lambda market_data: signal),
                "validate_entry": staticmethod(lambda current, market_data: True),
            },
        )()

    @staticmethod
    def _quote_meta(instrument_key="NSE_FO|12345"):
        return {
            "instrument_key": instrument_key,
            "expiry": "29-Sep-2026",
            "received_at": "2026-09-25T09:21:00+05:30",
            "age_s": 5.0,
            "source": "upstox",
            "data_source": "upstox",
            "provenance": "REAL_LIVE",
            "identity_verified": True,
        }

    @staticmethod
    def _identity_meta(instrument_key="NSE_FO|12345"):
        return {
            "expiry": "29-Sep-2026",
            "instrument_key": instrument_key,
        }

    def test_option_plugin_preserves_exact_contract_identity(self, monkeypatch):
        from strategy.plugins.option_buying import OptionBuyingStrategy

        payload = {
            "trade_side": "PE",
            "confidence_score": 72,
            "quality_grade": "B",
            "strike": 24200,
            "expiry": "29-Sep-2026",
            "instrument_key": "NSE_FO|54321",
            "exchange_segment": "NSE_FO",
            "entry_lo": 130.0,
            "entry_hi": 140.0,
            "stop_loss": 105.0,
            "target1": 168.0,
            "target2": 189.0,
        }
        monkeypatch.setattr(
            "django.core.cache.cache.get",
            lambda key, *args, **kwargs: payload if key == "ds_mse:NIFTY" else None,
        )

        signal = OptionBuyingStrategy().generate_signal({"index": "NIFTY"})

        assert signal.option_type == "PE"
        assert signal.meta["expiry"] == "29-Sep-2026"
        assert signal.meta["instrument_key"] == "NSE_FO|54321"
        assert signal.meta["exchange_segment"] == "NSE_FO"

    def test_option_bot_places_option_trade_with_deployment_link(
        self, user_with_profile, monkeypatch
    ):
        from autotrade.models import AutoTrade, StrategyDeployment
        from strategy import futures_runner as fr
        from strategy.base import SignalResult

        dep = StrategyDeployment.objects.create(
            user=user_with_profile,
            name="TEST BOT",
            strategy_type="CE_BUY",
            index="NIFTY",
            multiplier=1,
            paper_mode=True,
            state="WAITING",
            strategy_plugin="pcr_momentum",
            futures_instrument="NIFTY_FUT",
        )
        monkeypatch.setattr(
            fr,
            "_build_market_data",
            lambda idx, instr: {
                "spot": 24200.0,
                "atm": 24200,
                "index": idx,
                "candles_5m": [],
            },
        )
        monkeypatch.setattr(
            "autotrade.services.instrument_lookup.get_instrument_key",
            lambda index, strike, side: ("NSE_FO|12345", 65),
        )
        monkeypatch.setattr(
            "autotrade.tasks._quote_from_paper_cache",
            lambda index, strike, side, instrument_key=None: (
                150.0,
                self._quote_meta(),
            ),
        )
        signal = SignalResult(
            direction="BUY",
            option_type="CE",
            strike=24200,
            entry_price=150.0,
            stop_loss=112.5,
            targets=[180.0, 202.5],
            confidence=75,
            rationale="t",
            meta=self._identity_meta(),
        )

        fired = fr._process_deployment(dep, {"pcr_momentum": self._plugin(signal)})

        assert fired is True
        trade = AutoTrade.objects.get(deployment=dep)
        assert trade.option_type == "CE" and trade.paper_trade
        assert float(trade.entry_price) == pytest.approx(150.0)
        assert trade.instrument_token == "NSE_FO|12345"
        assert trade.expiry.isoformat() == "2026-09-29"
        assert trade.entry_quote_source == "upstox"
        assert trade.entry_quote_provenance == "REAL_LIVE"
        assert 0 < float(trade.sl_price) < float(trade.t1_price) < float(trade.target_price)
        dep.refresh_from_db()
        assert dep.state == "RUNNING" and dep.total_trades == 1

    def test_option_bot_preserves_pe_signal_side(
        self, user_with_profile, monkeypatch
    ):
        from autotrade.models import AutoTrade, StrategyDeployment
        from strategy import futures_runner as fr
        from strategy.base import SignalResult

        dep = StrategyDeployment.objects.create(
            user=user_with_profile,
            name="TEST PE BOT",
            strategy_type="PE_BUY",
            index="NIFTY",
            multiplier=1,
            paper_mode=True,
            state="WAITING",
            strategy_plugin="option_buying",
        )
        monkeypatch.setattr(
            fr,
            "_build_market_data",
            lambda idx, instr: {"spot": 24200.0, "index": idx, "candles_5m": []},
        )
        monkeypatch.setattr(
            "autotrade.services.instrument_lookup.get_instrument_key",
            lambda index, strike, side: ("NSE_FO|54321", 65),
        )
        monkeypatch.setattr(
            "autotrade.tasks._quote_from_paper_cache",
            lambda index, strike, side, instrument_key=None: (
                140.0,
                self._quote_meta("NSE_FO|54321"),
            ),
        )
        signal = SignalResult(
            direction="BUY",
            option_type="PE",
            strike=24200,
            entry_price=140.0,
            stop_loss=105.0,
            targets=[168.0, 189.0],
            confidence=75,
            rationale="Master engine: PE",
            meta=self._identity_meta("NSE_FO|54321"),
        )

        fired = fr._process_deployment(dep, {"option_buying": self._plugin(signal)})

        assert fired is True
        trade = AutoTrade.objects.get(deployment=dep)
        assert trade.option_type == "PE"
        assert trade.strike == 24200
        assert trade.instrument_token == "NSE_FO|54321"

    def test_option_bot_skips_conflicting_signal_side(
        self, user_with_profile, monkeypatch
    ):
        from autotrade.models import AutoTrade, StrategyDeployment
        from strategy import futures_runner as fr
        from strategy.base import SignalResult

        dep = StrategyDeployment.objects.create(
            user=user_with_profile,
            name="TEST CONFLICT BOT",
            strategy_type="CE_BUY",
            index="NIFTY",
            multiplier=1,
            paper_mode=True,
            state="WAITING",
            strategy_plugin="option_buying",
        )
        monkeypatch.setattr(
            fr,
            "_build_market_data",
            lambda idx, instr: {"spot": 24200.0, "index": idx, "candles_5m": []},
        )
        signal = SignalResult(
            direction="BUY",
            option_type="PE",
            strike=24200,
            confidence=75,
            rationale="Master engine: PE",
        )

        fired = fr._process_deployment(dep, {"option_buying": self._plugin(signal)})

        assert fired is False
        assert not AutoTrade.objects.filter(deployment=dep).exists()
        assert dep.state == "WAITING" and dep.total_trades == 0

    def test_option_bot_skips_before_0920(
        self, user_with_profile, monkeypatch
    ):
        import datetime as dt

        import pytz
        from autotrade.models import AutoTrade, StrategyDeployment
        from strategy import futures_runner as fr
        from strategy.base import SignalResult

        dep = StrategyDeployment.objects.create(
            user=user_with_profile,
            name="TEST OPENING BOT",
            strategy_type="CE_BUY",
            index="NIFTY",
            multiplier=1,
            paper_mode=True,
            state="WAITING",
            strategy_plugin="option_buying",
        )
        monkeypatch.setattr(
            fr,
            "_build_market_data",
            lambda idx, instr: {"spot": 24200.0, "index": idx, "candles_5m": []},
        )
        monkeypatch.setattr(
            fr.timezone,
            "now",
            lambda: pytz.timezone("Asia/Kolkata").localize(
                dt.datetime(2026, 9, 25, 9, 15)
            ),
        )
        monkeypatch.setattr(
            "autotrade.tasks._quote_from_paper_cache",
            lambda *args, **kwargs: (_ for _ in ()).throw(
                AssertionError("quote lookup must not run before 09:20")
            ),
        )
        signal = SignalResult(
            direction="BUY",
            option_type="CE",
            strike=24200,
            confidence=75,
            rationale="t",
        )

        fired = fr._process_deployment(dep, {"option_buying": self._plugin(signal)})

        assert fired is False
        assert not AutoTrade.objects.filter(deployment=dep).exists()

    def test_option_bot_skips_synthetic_quote(
        self, user_with_profile, monkeypatch
    ):
        from autotrade.models import AutoTrade, StrategyDeployment
        from strategy import futures_runner as fr
        from strategy.base import SignalResult

        dep = StrategyDeployment.objects.create(
            user=user_with_profile,
            name="TEST SYNTHETIC BOT",
            strategy_type="CE_BUY",
            index="NIFTY",
            multiplier=1,
            paper_mode=True,
            state="WAITING",
            strategy_plugin="option_buying",
        )
        monkeypatch.setattr(
            fr,
            "_build_market_data",
            lambda idx, instr: {"spot": 24200.0, "index": idx, "candles_5m": []},
        )
        monkeypatch.setattr(
            "autotrade.services.instrument_lookup.get_instrument_key",
            lambda index, strike, side: ("NSE_FO|12345", 65),
        )
        monkeypatch.setattr(
            "autotrade.tasks._quote_from_paper_cache",
            lambda *args, **kwargs: (
                None,
                {"reason": "synthetic_quote_rejected", "source": "synthetic"},
            ),
        )
        signal = SignalResult(
            direction="BUY",
            option_type="CE",
            strike=24200,
            confidence=75,
            rationale="t",
        )

        fired = fr._process_deployment(dep, {"option_buying": self._plugin(signal)})

        assert fired is False
        assert not AutoTrade.objects.filter(deployment=dep).exists()
        assert dep.state == "WAITING" and dep.total_trades == 0

    def test_option_bot_rejects_sell_signal(self, user_with_profile, monkeypatch):
        from autotrade.models import AutoTrade, StrategyDeployment
        from strategy import futures_runner as fr
        from strategy.base import SignalResult

        dep = StrategyDeployment.objects.create(
            user=user_with_profile,
            name="TEST SELL BOT",
            strategy_type="CE_BUY",
            index="NIFTY",
            multiplier=1,
            paper_mode=True,
            state="WAITING",
            strategy_plugin="option_buying",
        )
        monkeypatch.setattr(
            fr,
            "_build_market_data",
            lambda idx, instr: {"spot": 24200.0, "index": idx, "candles_5m": []},
        )
        monkeypatch.setattr(
            "autotrade.tasks._quote_from_paper_cache",
            lambda *args, **kwargs: (_ for _ in ()).throw(
                AssertionError("SELL signal must be rejected before quote lookup")
            ),
        )
        signal = SignalResult(
            direction="SELL",
            option_type="CE",
            strike=24200,
            confidence=75,
            rationale="t",
        )

        fired = fr._process_deployment(dep, {"option_buying": self._plugin(signal)})

        assert fired is False
        assert not AutoTrade.objects.filter(deployment=dep).exists()

    def test_option_bot_rejects_mismatched_quote_key(
        self, user_with_profile, monkeypatch
    ):
        from autotrade.models import AutoTrade, AutoTradeProfile, StrategyDeployment
        from strategy import futures_runner as fr
        from strategy.base import SignalResult

        dep = StrategyDeployment.objects.create(
            user=user_with_profile,
            name="TEST KEY BOT",
            strategy_type="CE_BUY",
            index="NIFTY",
            multiplier=1,
            paper_mode=True,
            state="WAITING",
            strategy_plugin="option_buying",
        )
        profile = AutoTradeProfile.objects.get(user=user_with_profile)
        monkeypatch.setattr(
            "autotrade.services.instrument_lookup.get_instrument_key",
            lambda index, strike, side: ("NSE_FO|12345", 65),
        )
        monkeypatch.setattr(
            "autotrade.tasks._quote_from_paper_cache",
            lambda index, strike, side, instrument_key=None: (
                150.0,
                self._quote_meta("NSE_FO|54321"),
            ),
        )
        signal = SignalResult(
            direction="BUY",
            option_type="CE",
            strike=24200,
            confidence=75,
            rationale="t",
            meta=self._identity_meta(),
        )

        fired = fr._execute_option_signal(
            dep,
            signal,
            {"spot": 24200.0, "index": "NIFTY", "candles_5m": []},
            profile,
            "option_buying",
        )

        assert fired is False
        assert not AutoTrade.objects.filter(deployment=dep).exists()

    def test_option_bot_rejects_missing_signal_identity(
        self, user_with_profile, monkeypatch
    ):
        from autotrade.models import AutoTrade, StrategyDeployment
        from strategy import futures_runner as fr
        from strategy.base import SignalResult

        dep = StrategyDeployment.objects.create(
            user=user_with_profile,
            name="TEST IDENTITY BOT",
            strategy_type="CE_BUY",
            index="NIFTY",
            multiplier=1,
            paper_mode=True,
            state="WAITING",
            strategy_plugin="option_buying",
        )
        monkeypatch.setattr(
            fr,
            "_build_market_data",
            lambda idx, instr: {"spot": 24200.0, "index": idx, "candles_5m": []},
        )
        monkeypatch.setattr(
            "autotrade.tasks._quote_from_paper_cache",
            lambda *args, **kwargs: (_ for _ in ()).throw(
                AssertionError("quote lookup must not run without signal identity")
            ),
        )
        signal = SignalResult(
            direction="BUY",
            option_type="CE",
            strike=24200,
            confidence=75,
            rationale="t",
        )

        fired = fr._process_deployment(dep, {"option_buying": self._plugin(signal)})

        assert fired is False
        assert not AutoTrade.objects.filter(deployment=dep).exists()

    def test_option_bot_rejects_quote_expiry_mismatch(
        self, user_with_profile, monkeypatch
    ):
        from autotrade.models import AutoTrade, StrategyDeployment
        from strategy import futures_runner as fr
        from strategy.base import SignalResult

        dep = StrategyDeployment.objects.create(
            user=user_with_profile,
            name="TEST EXPIRY BOT",
            strategy_type="CE_BUY",
            index="NIFTY",
            multiplier=1,
            paper_mode=True,
            state="WAITING",
            strategy_plugin="option_buying",
        )
        profile = user_with_profile.autotrade_profile
        monkeypatch.setattr(
            "autotrade.services.instrument_lookup.get_instrument_key",
            lambda index, strike, side: ("NSE_FO|12345", 65),
        )
        quote_meta = self._quote_meta()
        quote_meta["expiry"] = "30-Sep-2026"
        monkeypatch.setattr(
            "autotrade.tasks._quote_from_paper_cache",
            lambda index, strike, side, instrument_key=None: (150.0, quote_meta),
        )
        signal = SignalResult(
            direction="BUY",
            option_type="CE",
            strike=24200,
            entry_price=150.0,
            stop_loss=112.5,
            targets=[180.0, 202.5],
            confidence=75,
            rationale="t",
            meta=self._identity_meta(),
        )

        fired = fr._execute_option_signal(
            dep,
            signal,
            {"spot": 24200.0, "index": "NIFTY", "candles_5m": []},
            profile,
            "option_buying",
        )

        assert fired is False
        assert not AutoTrade.objects.filter(deployment=dep).exists()

    def test_option_bot_skips_after_1430(self, user_with_profile, monkeypatch):
        import datetime as dt

        import pytz
        from autotrade.models import AutoTrade, StrategyDeployment
        from strategy import futures_runner as fr
        from strategy.base import SignalResult

        dep = StrategyDeployment.objects.create(
            user=user_with_profile,
            name="TEST CLOSE BOT",
            strategy_type="CE_BUY",
            index="NIFTY",
            multiplier=1,
            paper_mode=True,
            state="WAITING",
            strategy_plugin="option_buying",
        )
        monkeypatch.setattr(
            fr,
            "_build_market_data",
            lambda idx, instr: {"spot": 24200.0, "index": idx, "candles_5m": []},
        )
        monkeypatch.setattr(
            fr.timezone,
            "now",
            lambda: pytz.timezone("Asia/Kolkata").localize(
                dt.datetime(2026, 9, 25, 14, 31)
            ),
        )
        monkeypatch.setattr(
            "autotrade.tasks._quote_from_paper_cache",
            lambda *args, **kwargs: (_ for _ in ()).throw(
                AssertionError("quote lookup must stop at 14:30")
            ),
        )
        signal = SignalResult(
            direction="BUY",
            option_type="CE",
            strike=24200,
            confidence=75,
            rationale="t",
        )

        fired = fr._process_deployment(dep, {"option_buying": self._plugin(signal)})

        assert fired is False
        assert not AutoTrade.objects.filter(deployment=dep).exists()


@pytest.mark.django_db
class TestCanonicalSignalContractIdentity:
    """A canonical signal (TradeSignal:<pk>) may only be executed against the
    exact contract it was accepted on. Both fan-out paths used to re-resolve a
    nearest-expiry contract at execution time, so a fill could land on a
    different contract than the one that produced the levels."""

    @pytest.fixture
    def tracked_user(self, db):
        from autotrade.models import AutoTradeProfile

        user = User.objects.create_user(username="identuser", password="x")
        profile, _ = AutoTradeProfile.objects.get_or_create(user=user)
        profile.paper_mode = True
        profile.enabled = True
        profile.virtual_balance = 1_000_000
        profile.lots_per_trade = 1
        profile.max_open_trades = 5
        profile.save()
        return user

    def test_execute_auto_trade_fails_closed_without_identity(self, tracked_user, monkeypatch):
        from autotrade.models import AutoTrade
        from autotrade.tasks import execute_auto_trade

        def _boom(*a, **kw):
            raise AssertionError("no execution may be attempted without contract identity")

        monkeypatch.setattr("autotrade.services.fast_orders.run_fast_execute", _boom)
        monkeypatch.setattr("autotrade.tasks._legacy_execute", _boom)
        monkeypatch.setattr("autotrade.services.ws_trigger.arm_trigger", _boom)

        executed = execute_auto_trade.run(
            index="NIFTY", strike=24200, option_type="CE",
            entry_price=100.0, sl_price=75.0, target_price=135.0,
            signal_ref="TradeSignal:4242",
        )

        assert executed == 0
        assert not AutoTrade.objects.filter(signal_ref="TradeSignal:4242").exists()

    def test_execute_auto_trade_proceeds_with_identity(self, tracked_user, monkeypatch):
        from types import SimpleNamespace

        from autotrade.tasks import execute_auto_trade

        seen = {}

        def _fake_fast(**kw):
            seen.update(kw)
            return [SimpleNamespace(success=True, skip_reason="")]

        monkeypatch.setattr("autotrade.services.fast_orders.run_fast_execute", _fake_fast)
        monkeypatch.setattr("autotrade.services.ws_trigger.arm_trigger", lambda **kw: False)

        executed = execute_auto_trade.run(
            index="NIFTY", strike=24200, option_type="CE",
            entry_price=100.0, sl_price=75.0, target_price=135.0,
            signal_ref="TradeSignal:4242",
            expiry="2026-09-29", instrument_key="NSE_FO|69797", lot_size=65,
        )

        assert executed == 1
        assert seen["instrument_key"] == "NSE_FO|69797"
        assert seen["expiry"] == "2026-09-29"

    def test_paper_trade_signal_fails_closed_without_identity(self, tracked_user, monkeypatch):
        from accounts.models import TradeSignal
        from autotrade.models import AutoTrade
        from autotrade.tasks import paper_trade_signal

        sig = TradeSignal.objects.create(
            index="NIFTY", direction="CE", strategy_source="TREND",
            confidence="HIGH", confidence_score=80, spot=24200, atm=24200,
            strike=24200, entry_lo=100, entry_hi=110, stop_loss=75,
            target1=120, target2=135,
        )
        monkeypatch.setattr(
            "autotrade.services.engine_weights.get_engine_weight",
            lambda *a, **kw: {"weight": 1, "reason": ""},
        )
        monkeypatch.setattr(
            "autotrade.tasks._get_live_ltp",
            lambda *a, **kw: (_ for _ in ()).throw(
                AssertionError("no nearest-expiry lookup allowed for a canonical signal")
            ),
        )

        result = paper_trade_signal.run(
            index="NIFTY", strike=24200, option_type="CE",
            entry_price=100, sl_price=75, target_price=135,
            signal_ref=f"TradeSignal:{sig.pk}",
        )

        assert "skipped" in str(result).lower()
        assert not AutoTrade.objects.filter(signal_ref=f"TradeSignal:{sig.pk}").exists()

    def test_paper_trade_signal_skips_unverified_quote(self, tracked_user, monkeypatch):
        from datetime import date

        from accounts.models import TradeSignal
        from autotrade.models import AutoTrade
        from autotrade.tasks import paper_trade_signal

        sig = TradeSignal.objects.create(
            index="NIFTY", direction="CE", strategy_source="TREND",
            confidence="HIGH", confidence_score=80, spot=24200, atm=24200,
            strike=24200, entry_lo=100, entry_hi=110, stop_loss=75,
            target1=120, target2=135,
            expiry=date(2026, 9, 29), instrument_key="NSE_FO|69797", lot_size=65,
        )
        monkeypatch.setattr(
            "autotrade.services.engine_weights.get_engine_weight",
            lambda *a, **kw: {"weight": 1, "reason": ""},
        )
        monkeypatch.setattr(
            "autotrade.tasks._quote_from_paper_cache",
            lambda *a, **kw: (None, {"reason": "contract_identity_mismatch",
                                     "identity_verified": False}),
        )

        result = paper_trade_signal.run(
            index="NIFTY", strike=24200, option_type="CE",
            entry_price=100, sl_price=75, target_price=135,
            signal_ref=f"TradeSignal:{sig.pk}",
            expiry="2026-09-29", instrument_key="NSE_FO|69797", lot_size=65,
        )

        assert "skipped" in str(result).lower()
        assert not AutoTrade.objects.filter(signal_ref=f"TradeSignal:{sig.pk}").exists()

    def test_paper_trade_signal_fills_at_verified_quote(self, tracked_user, monkeypatch):
        from datetime import date

        from accounts.models import TradeSignal
        from autotrade.models import AutoTrade
        from autotrade.tasks import paper_trade_signal

        sig = TradeSignal.objects.create(
            index="NIFTY", direction="CE", strategy_source="TREND",
            confidence="HIGH", confidence_score=80, spot=24200, atm=24200,
            strike=24200, entry_lo=100, entry_hi=110, stop_loss=75,
            target1=120, target2=135,
            expiry=date(2026, 9, 29), instrument_key="NSE_FO|69797", lot_size=65,
        )
        quote_meta = {
            "instrument_key": "NSE_FO|69797", "expiry": "29-SEP-2026",
            "source": "upstox", "data_source": "upstox",
            "received_at": "2026-09-25T10:05:00+05:30", "age_s": 2.0,
            "provenance": "REAL_LIVE", "identity_verified": True, "ltp": 108.0,
        }
        monkeypatch.setattr(
            "autotrade.services.engine_weights.get_engine_weight",
            lambda *a, **kw: {"weight": 1, "reason": ""},
        )
        monkeypatch.setattr(
            "autotrade.tasks._quote_from_paper_cache",
            lambda *a, **kw: (108.0, quote_meta),
        )
        monkeypatch.setattr(
            "autotrade.tasks._get_live_ltp",
            lambda *a, **kw: (_ for _ in ()).throw(
                AssertionError("verified fills must not fall back to a strike lookup")
            ),
        )

        result = paper_trade_signal.run(
            index="NIFTY", strike=24200, option_type="CE",
            entry_price=100, sl_price=75, target_price=135,
            signal_ref=f"TradeSignal:{sig.pk}",
            expiry="2026-09-29", instrument_key="NSE_FO|69797", lot_size=65,
        )

        assert "created 1" in str(result)
        trade = AutoTrade.objects.get(user=tracked_user, signal_ref=f"TradeSignal:{sig.pk}")
        assert float(trade.entry_price) == 108.0
        assert trade.instrument_token == "NSE_FO|69797"
        assert trade.expiry == date(2026, 9, 29)
        assert trade.entry_quote_provenance == "REAL_LIVE"
        assert trade.entry_quote_source == "upstox"
        assert float(trade.entry_quote_age_s) == 2.0

    def test_legacy_call_without_signal_ref_keeps_working(self, tracked_user, monkeypatch):
        """Manual/legacy callers carry no TradeSignal reference — they keep the
        historical strike-lookup fill instead of being blocked by this gate."""
        from autotrade.models import AutoTrade
        from autotrade.tasks import paper_trade_signal

        monkeypatch.setattr(
            "autotrade.services.engine_weights.get_engine_weight",
            lambda *a, **kw: {"weight": 1, "reason": ""},
        )
        monkeypatch.setattr("autotrade.tasks._get_live_ltp", lambda *a, **kw: 105.0)

        result = paper_trade_signal.run(
            index="NIFTY", strike=24200, option_type="CE",
            entry_price=105, sl_price=78, target_price=140,
        )

        assert "created 1" in str(result)
        assert AutoTrade.objects.filter(user=tracked_user, strike=24200).count() == 1

    def test_unverified_fill_does_not_consume_daily_claim(self, tracked_user, monkeypatch):
        """The verified-fill gate must run BEFORE claim_daily_contract, otherwise a
        quote outage silently burns the user's one-per-day contract claim."""
        from autotrade.models import AutoTrade, AutoTradeProfile
        from autotrade.tasks import _execute_for_user

        profile = AutoTradeProfile.objects.get(user=tracked_user)
        claim = Mock(side_effect=AssertionError("claim must not be consumed"))
        monkeypatch.setattr("autotrade.services.quote_gate.claim_daily_contract", claim)
        monkeypatch.setattr(
            "autotrade.tasks._quote_from_paper_cache",
            lambda *a, **kw: (None, {"reason": "data_cache_stale",
                                     "identity_verified": False}),
        )

        _execute_for_user(
            profile, "NSE_FO|69797", 65, "NIFTY", 24200, "CE",
            100.0, 75.0, 135.0, "HIGH", "TradeSignal:4242",
            apply_engine_weight=False, expiry="2026-09-29",
        )

        claim.assert_not_called()
        assert not AutoTrade.objects.filter(signal_ref="TradeSignal:4242").exists()
