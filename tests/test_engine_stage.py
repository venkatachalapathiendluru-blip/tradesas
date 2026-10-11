"""Engine stages — shadow / paper / live (autotrade/services/engine_stage.py)."""
import datetime as dt

import pytest
from django.utils import timezone

pytestmark = [pytest.mark.engine_stage, pytest.mark.django_db]


def _sig(src, pnl, i, outcome=None):
    from accounts.models import TradeSignal

    s = TradeSignal.objects.create(index="NIFTY", direction="CE", confidence="HIGH", strike=22500 + i, spot=22500,
                                   atm=22500, pcr=1.0, vix=14, entry_lo=100, entry_hi=103, stop_loss=90, target1=120,
                                   target2=140, strategy_source=src,
                                   outcome=outcome or ("WIN_T1" if pnl > 0 else "LOSS"), pnl_pct=pnl)
    TradeSignal.objects.filter(pk=s.pk).update(generated_at=timezone.now() - dt.timedelta(days=1))
    return s


def _fresh():
    from django.core.cache import cache

    cache.delete_pattern("engine_stage:*")


def test_defaults_trend_paper_others_shadow():
    from autotrade.services.engine_stage import allows, stage_info

    _fresh()
    assert stage_info("TREND")["stage"] == "PAPER"
    assert stage_info("VOLPROFILE")["stage"] == "SHADOW"
    assert allows("VOLPROFILE", live=False)[0] is False
    assert allows("TREND", live=False)[0] is True
    assert allows("TREND", live=True)[0] is False           # no paper record yet


def test_shadow_engine_earns_paper_with_a_good_signal_record():
    from autotrade.services.engine_stage import stage_info

    _fresh()
    for i in range(30):
        _sig("OCCHAIN", 12.0 if i % 3 else -10.0, i)        # 20 wins x 12, 10 losses x -10 → PF 2.4
    info = stage_info("OCCHAIN")
    assert info["stage"] == "PAPER" and "promoted from shadow" in info["reason"]


def test_go_live_needs_a_paper_record(django_user_model):
    from autotrade.models import AutoTrade
    from autotrade.services.engine_stage import stage_info

    _fresh()
    user = django_user_model.objects.create_user("es_user", password="x")
    for i in range(60):
        s = _sig("TREND", 10.0, i)
        AutoTrade.objects.create(user=user, index="NIFTY", strike=22500 + i, option_type="CE", lots=1, lot_size=65,
                                 quantity=65, entry_price=100, sl_price=88, target_price=130, status="CLOSED",
                                 paper_trade=True, pnl=500 if i % 4 else -300, net_pnl=500 if i % 4 else -300,
                                 signal_ref=f"TradeSignal:{s.id}", closed_at=timezone.now())
    info = stage_info("TREND")
    assert info["stage"] == "LIVE" and info["live_ready"] and info["paper"]["n"] == 60


def test_override_setting(settings):
    from autotrade.services.engine_stage import stage_info

    _fresh()
    settings.ENGINE_STAGE_OVERRIDES = {"VOLPROFILE": "PAPER"}
    assert stage_info("VOLPROFILE")["stage"] == "PAPER"


def test_shadow_signal_is_not_dispatched():
    from types import SimpleNamespace

    from autotrade.services.signal_sources import dispatch_opted_in_signal

    _fresh()
    sig = SimpleNamespace(strategy_source="VOLPROFILE", direction="CE", outcome="PENDING",
                          expiry=dt.date(2026, 10, 13), instrument_key="NSE_FO|1", reason="setup", pk=1)
    assert dispatch_opted_in_signal(sig) is False
