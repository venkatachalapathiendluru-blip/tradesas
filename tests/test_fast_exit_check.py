"""3-second exit check (autotrade.fast_exit_check) + per-trade lock in _check_trade."""
from unittest.mock import patch

import pytest
from django.core.cache import cache

from autotrade import tasks


@pytest.mark.django_db
def test_fast_check_runs_check_trade_for_open_trades_only(django_user_model):
    from autotrade.models import AutoTrade

    u = django_user_model.objects.create_user("fx_u", password="x")
    kw = dict(user=u, index="NIFTY", strike=22500, option_type="PE", lots=1, lot_size=65, quantity=65,
              entry_price=100, sl_price=80, target_price=130, paper_trade=True)
    AutoTrade.objects.create(status="OPEN", **kw)
    AutoTrade.objects.create(status="CLOSED", **kw)
    cache.delete("fast_exit_check:run")
    with patch.object(tasks, "_is_market_hours", return_value=True), \
            patch.object(tasks, "_check_trade") as chk:
        assert tasks.fast_exit_check() == "checked 1"
    assert chk.call_count == 1


def test_overlapping_fast_runs_are_skipped():
    cache.set("fast_exit_check:run", 1, 15)
    with patch.object(tasks, "_is_market_hours", return_value=True):
        assert tasks.fast_exit_check() == "previous run still active"
    cache.delete("fast_exit_check:run")


@pytest.mark.django_db
def test_check_trade_lock_prevents_concurrent_evaluation(django_user_model):
    from autotrade.models import AutoTrade

    u = django_user_model.objects.create_user("fx_u2", password="x")
    t = AutoTrade.objects.create(user=u, index="NIFTY", strike=22500, option_type="PE", lots=1, lot_size=65,
                                 quantity=65, entry_price=100, sl_price=80, target_price=130, paper_trade=True,
                                 status="OPEN")
    cache.set(f"chk_trade:{t.pk}", 1, 30)                 # another run holds the trade
    with patch.object(tasks, "_check_trade_inner") as inner:
        tasks._check_trade(t)
    assert not inner.called
    cache.delete(f"chk_trade:{t.pk}")


@pytest.mark.django_db
def test_stale_copy_of_a_closed_trade_is_not_re_evaluated(django_user_model):
    from autotrade.models import AutoTrade

    u = django_user_model.objects.create_user("fx_u3", password="x")
    t = AutoTrade.objects.create(user=u, index="NIFTY", strike=22500, option_type="PE", lots=1, lot_size=65,
                                 quantity=65, entry_price=100, sl_price=80, target_price=130, paper_trade=True,
                                 status="OPEN")
    stale = AutoTrade.objects.get(pk=t.pk)                 # copy fetched by the 60 s monitor
    AutoTrade.objects.filter(pk=t.pk).update(status="CLOSED")   # 3 s check closed it meanwhile
    with patch.object(tasks, "_check_trade_inner") as inner:
        tasks._check_trade(stale)
    assert not inner.called and stale.status == "CLOSED"
