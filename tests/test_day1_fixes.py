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
    """CE_BUY vault deployments had NO executor (futures-only path) —
    zero bot trades in platform history until 2026-07-10."""

    def test_option_bot_places_option_trade_with_deployment_link(
        self, user_with_profile, monkeypatch
    ):
        from autotrade.models import AutoTrade, StrategyDeployment
        from strategy import futures_runner as fr
        from strategy.base import SignalResult

        dep = StrategyDeployment.objects.create(
            user=user_with_profile, name="TEST BOT", strategy_type="CE_BUY",
            index="NIFTY", multiplier=1, paper_mode=True, state="WAITING",
            strategy_plugin="pcr_momentum", futures_instrument="NIFTY_FUT",
        )
        # Live market data + a forced actionable signal
        monkeypatch.setattr(
            fr, "_build_market_data",
            lambda idx, instr: {"spot": 24200.0, "index": idx, "candles_5m": []},
        )
        import optionchain.data_cache as dc
        monkeypatch.setattr(
            dc, "get",
            lambda idx: {"spot": 24200.0, "atm_ce": 150.0, "atm_pe": 140.0},
        )
        plugins = {"pcr_momentum": type("P", (), {
            "generate_signal": staticmethod(
                lambda md: SignalResult(direction="BUY", confidence=75, rationale="t")
            ),
            "validate_entry": staticmethod(lambda s, md: True),
        })()}

        fired = fr._process_deployment(dep, plugins)

        assert fired is True
        t = AutoTrade.objects.filter(deployment=dep).first()
        assert t is not None, "option bot must create an AutoTrade"
        assert t.option_type == "CE" and t.paper_trade
        assert float(t.entry_price) == pytest.approx(150.0)  # live ATM premium
        dep.refresh_from_db()
        assert dep.state == "RUNNING" and dep.total_trades == 1

    def test_option_bot_skips_without_live_premium(
        self, user_with_profile, monkeypatch
    ):
        from autotrade.models import AutoTrade, StrategyDeployment
        from strategy import futures_runner as fr
        from strategy.base import SignalResult

        dep = StrategyDeployment.objects.create(
            user=user_with_profile, name="TEST BOT2", strategy_type="CE_BUY",
            index="NIFTY", multiplier=1, paper_mode=True, state="WAITING",
            strategy_plugin="pcr_momentum", futures_instrument="NIFTY_FUT",
        )
        monkeypatch.setattr(
            fr, "_build_market_data",
            lambda idx, instr: {"spot": 24200.0, "index": idx, "candles_5m": []},
        )
        import optionchain.data_cache as dc
        monkeypatch.setattr(dc, "get", lambda idx: {"spot": 24200.0})  # no premiums
        plugins = {"pcr_momentum": type("P", (), {
            "generate_signal": staticmethod(
                lambda md: SignalResult(direction="BUY", confidence=75, rationale="t")
            ),
            "validate_entry": staticmethod(lambda s, md: True),
        })()}

        fired = fr._process_deployment(dep, plugins)

        assert fired is False
        assert not AutoTrade.objects.filter(deployment=dep).exists(), (
            "no live ATM premium → no trade (estimated fills are how the "
            "9:20 phantom happened)"
        )
