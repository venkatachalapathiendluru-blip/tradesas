"""A deployment whose index has no contract (MULTI, STOCKS…) is skipped with a
reason — never evaluated with NIFTY_FUT defaults (2026-10-16)."""
from types import SimpleNamespace

import pytest


@pytest.mark.django_db
def test_basket_index_deployment_is_skipped_with_reason(monkeypatch):
    from django.core.cache import cache

    from strategy import futures_runner as fr

    from django.contrib.auth import get_user_model

    from autotrade.models import AutoTradeProfile

    user = get_user_model().objects.create_user("basket_u", password="x")
    prof, _ = AutoTradeProfile.objects.get_or_create(user=user)
    prof.futures_enabled = True
    prof.save()
    user.refresh_from_db()
    dep = SimpleNamespace(id=987654, user=user, strategy_type="FUTURES_L", index="MULTI",
                          futures_instrument=None, state="WAITING")
    monkeypatch.setattr(fr, "_resolve_plugin_name", lambda d: "p")

    def _no_market_data(*a, **k):
        raise AssertionError("market data must not be built for an unknown contract")

    monkeypatch.setattr(fr, "_build_market_data", _no_market_data)
    assert fr._process_deployment(dep, {"p": object()}) is False
    assert "no tradable contract for 'MULTI'" in cache.get("dep_status:987654")["rationale"]
