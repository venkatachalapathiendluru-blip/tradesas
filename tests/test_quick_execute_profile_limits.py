"""War Room one-click/auto entries must obey the AutoTrade profile limits."""

import json
from datetime import timedelta
from unittest import mock

import pytest
from django.contrib.auth import get_user_model
from django.test import RequestFactory
from django.utils import timezone

from accounts.models import TradeSignal
from autotrade.api_views import quick_execute
from autotrade.models import AutoTrade, AutoTradeProfile


@pytest.fixture
def user(db):
    u = get_user_model().objects.create_user("qe_limits", password="x")
    AutoTradeProfile.objects.create(
        user=u, paper_mode=True, indices="NIFTY", max_open_trades=1, lots_per_trade=1,
    )
    return u


def _sig(index):
    return TradeSignal.objects.create(
        index=index, direction="CE", strategy_source="VOLPROFILE", confidence="HIGH",
        confidence_score=80, spot=24000, atm=24000, strike=24000, entry_lo=100,
        entry_hi=110, target1=135, target2=150, stop_loss=70, pcr=1.0, vix=14.0,
        outcome="PENDING", generated_at=timezone.now() - timedelta(minutes=1),
    )


def _post(user, index, ref, paper=True, lots=1):
    r = RequestFactory().post(
        "/autotrade/api/quick-execute/", content_type="application/json",
        data=json.dumps({"index": index, "strike": 24000, "option_type": "CE",
                         "entry_price": 105, "paper": paper, "lots": lots, "signal_ref": ref}),
    )
    r.user = user
    with mock.patch("autotrade.api_views._entries_allowed_now", return_value=(True, "")):
        return quick_execute(r)


@pytest.mark.django_db
def test_auto_entry_rejected_for_index_outside_profile(user):
    s = _sig("SENSEX")
    resp = _post(user, "SENSEX", f"WAR_ROOM_AUTO:VOLPROFILE:{s.pk}")
    assert resp.status_code == 400 and b"not in your AutoTrade indices" in resp.content
    assert AutoTrade.objects.count() == 0


@pytest.mark.django_db
def test_auto_entry_rejected_when_max_open_reached(user):
    AutoTrade.objects.create(user=user, index="NIFTY", strike=23000, option_type="PE",
                             lots=1, lot_size=65, quantity=65, entry_price=100,
                             sl_price=75, target_price=135, status="OPEN", paper_trade=True)
    s = _sig("NIFTY")
    resp = _post(user, "NIFTY", f"WAR_ROOM_AUTO:VOLPROFILE:{s.pk}")
    assert resp.status_code == 400 and b"Max open trades" in resp.content


@pytest.mark.django_db
def test_live_manual_lots_above_limit_rejected(user):
    # A Live account — a Paper account's live request is refused earlier (H1).
    AutoTradeProfile.objects.filter(user=user).update(paper_mode=False)
    resp = _post(user, "NIFTY", "MANUAL", paper=False, lots=11)
    assert resp.status_code == 400 and b"exceeds your limit" in resp.content


@pytest.mark.django_db
def test_kill_switch_blocks_live_manual(user):
    AutoTradeProfile.objects.filter(user=user).update(kill_switch=True, paper_mode=False)
    resp = _post(user, "NIFTY", "MANUAL", paper=False)
    assert resp.status_code == 400 and b"Kill switch" in resp.content


@pytest.mark.django_db
def test_auto_entry_rejected_for_auto_disabled_engine(user):
    s = _sig("NIFTY")
    with mock.patch(
        "autotrade.services.engine_weights.apply_weight_to_lots",
        return_value=(0, {"reason": "win rate 0% over 11 decided"}),
    ):
        resp = _post(user, "NIFTY", f"WAR_ROOM_AUTO:VOLPROFILE:{s.pk}")
    assert resp.status_code == 400 and b"auto-execution disabled" in resp.content
    assert AutoTrade.objects.count() == 0
